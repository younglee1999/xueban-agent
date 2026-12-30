from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from starlette.requests import Request

from app import quota
from app.db.models import Child, DecisionLog, Exercise, User
from app.llm import MockModel, ModelConfig, OpenAICompatModel
from app.llm.types import LLMError
from app.main import create_app
from tests.test_app import add_child, first_point, make_settings, signup


@pytest.fixture
def app(tmp_path):
    instance = create_app(make_settings(tmp_path), model_override=MockModel(seed=7))
    yield instance
    instance.state.engine.dispose()


def issuer(app):
    client = signup(app, "studio")
    with app.state.sessions.begin() as db:
        studio = db.scalar(select(User).where(User.account == "studio"))
        studio.role = "institution"
        studio.can_issue = True
    return client


def issue(client, kind="count", amount=5):
    r = client.post("/api/quota/codes", json={"kind": kind, "amount": amount})
    assert r.status_code == 200, r.text
    return r.json()


def redeem(client, code):
    return client.post("/api/quota/redeem", json={"code": code})


def status(client):
    return client.get("/api/quota").json()


def exercise(client, child):
    r = client.post(f"/api/children/{child}/exercises", json={"kp_id": first_point(client, child)})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_issue_rights_revoke_and_redeem_once(app):
    admin = issuer(app)
    a, b = signup(app, "alice"), signup(app, "bobby")
    assert a.post("/api/quota/codes", json={"kind": "month", "amount": 7}).status_code == 403
    assert a.get("/api/quota/codes").status_code == 403
    assert admin.post("/api/quota/codes", json={"kind": "month", "amount": 0}).status_code == 422
    ticket = issue(admin)
    assert ticket["code"] not in admin.get("/api/quota/codes").text
    assert a.post("/api/quota/preview", json={"code": ticket["code"]}).json()["amount"] == 5
    assert status(a)["balance"] == 10
    with ThreadPoolExecutor(10) as pool:
        results = list(pool.map(lambda c: redeem(c, ticket["code"]), [a, b] * 5))
    assert sorted(r.status_code for r in results) == [200] + [409] * 9
    assert sorted(status(c)["balance"] for c in (a, b)) == [10, 15]
    assert redeem(a, ticket["code"]).status_code >= 400
    ticket = issue(admin)
    assert admin.post(f"/api/quota/codes/{ticket['id']}/revoke").is_success
    assert not redeem(b, ticket["code"]).is_success


def test_quota_order_midnight_and_renewal(app, monkeypatch):
    now = datetime(2028, 1, 31, 15, 59)
    monkeypatch.setattr(quota, "utcnow", lambda: now)
    admin = issuer(app)
    a = signup(app, "parent")
    child = add_child(a)
    assert redeem(a, issue(admin, "month", 1)["code"]).is_success
    assert status(a)["subscription"]["ends_at"].startswith("2028-02-29T23:59")
    ex = exercise(a, child)
    assert status(a)["daily_remaining"] == 0
    assert status(a)["balance"] == 10
    path = f"/api/exercises/{ex}/hint"
    headers = {"Idempotency-Key": "retry-same-hint"}
    assert a.post(path, json={}, headers=headers).is_success
    assert a.post(path, json={}, headers=headers).status_code == 409
    assert status(a)["balance"] == 9
    now = datetime(2028, 1, 31, 16)
    assert status(a)["daily_remaining"] == 1
    for kind in ("week", "quarter", "year"):
        assert redeem(a, issue(admin, kind, 7)["code"]).is_success
    assert status(a)["daily_limit"] == 1
    now = datetime(2028, 2, 29, 15, 59)
    assert status(a)["daily_limit"] == 7
    now = datetime(2030, 1, 1)
    assert status(a)["subscription"] is None and status(a)["balance"] == 9
    codes = [issue(admin, "week", amount)["code"] for amount in (3, 8)]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda code: redeem(a, code), codes))
    assert all(result.is_success for result in results)
    first, second = status(a)["subscriptions"]
    assert first["ends_at"] == second["starts_at"]
    assert {first["daily_limit"], second["daily_limit"]} == {3, 8}
    assert datetime.fromisoformat(second["ends_at"]) - datetime.fromisoformat(first["starts_at"]) == timedelta(days=14)


def test_failed_hint_and_last_credit(app, monkeypatch):
    a = signup(app, "parent")
    child = add_child(a)
    ex = exercise(a, child)
    path = f"/api/exercises/{ex}/hint"

    async def unavailable(*args, **kwargs):
        raise LLMError("暂不可用")

    with monkeypatch.context() as patch:
        patch.setattr("app.harness.invoke.ask_json", unavailable)
        assert a.post(path, json={}).is_success
        assert status(a)["balance"] == 9
    for _ in range(8):
        assert a.post(path, json={}).is_success
    assert status(a)["balance"] == 1
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: a.post(path, json={}).status_code, range(2)))
    assert sorted(results) == [200, 402]
    assert status(a)["balance"] == 0
    assert a.get(f"/api/exercises/{ex}").is_success
    assert a.post(path, json={}).status_code == 402
    assert redeem(a, issue(issuer(app), "count", 3)["code"]).json()["balance"] == 3


def test_midnight_hold_and_expired_response(app, monkeypatch):
    now = datetime(2028, 1, 1, 15, 59, 58)
    monkeypatch.setattr(quota, "utcnow", lambda: now)
    a = signup(app, "parent")
    child = add_child(a)
    ex = exercise(a, child)
    path = f"/api/exercises/{ex}"
    assert redeem(a, issue(issuer(app), "week", 1)["code"]).is_success

    async def just_after_midnight(*args, **kwargs):
        nonlocal now
        now += timedelta(seconds=5)
        return {"hint": "先把已知条件列出来。"}

    monkeypatch.setattr("app.harness.invoke.ask_json", just_after_midnight)
    assert a.post(path + "/hint", json={"level": 1}).is_success
    assert status(a)["daily_remaining"] == 1
    assert status(a)["balance"] == 9
    assert a.get(path).json()["last_hint"] == "先把已知条件列出来。"

    async def late(*args, **kwargs):
        nonlocal now
        now += quota.HOLD_TIME
        return {"hint": "迟到的提示"}

    monkeypatch.setattr("app.harness.invoke.ask_json", late)
    assert a.post(path + "/hint", json={"level": 3}).status_code == 409
    assert a.get(path).json()["hints_used"] == 1
    assert status(a)["daily_remaining"] == 1
    assert status(a)["balance"] == 9


def test_chat_empty_retry_and_history(app, monkeypatch):
    a = signup(app, "parent")
    child = add_child(a)
    stem = "计算 12 + 30 = ?"
    thread = a.post(f"/api/children/{child}/ask", data={"subject": "math", "text": stem}).json()["thread"]
    path = f"/api/ask/{thread['id']}"
    assert a.put(path + "/confirm", json={"stem": stem}).is_success
    assert status(a)["balance"] == 10
    assert a.post(path + "/chat", json={"message": "怎么列式"}).is_success
    assert a.post(path + "/chat", json={"message": "然后呢"}).is_success
    assert status(a)["balance"] == 8

    async def blank(*args, **kwargs):
        return {"reply": "  "}

    monkeypatch.setattr("app.harness.invoke.ask_json", blank)
    assert a.post(path + "/chat", json={"message": "再想想"}).is_success
    assert a.get(path).json()["child_id"] == child
    assert status(a)["balance"] == 8


@pytest.mark.parametrize("release_first", [False, True])
def test_daily_credit_beats_balance_when_other_request_fails(app, release_first):
    a = signup(app, "parent")
    assert redeem(a, issue(issuer(app), "week", 1)["code"]).is_success
    uid = a.get("/api/auth/me").json()["user"]["id"]
    request = Request({"type": "http", "app": app, "headers": []})
    first, second = quota.ReplyMeter(request, uid), quota.ReplyMeter(request, uid)
    first.begin()
    second.begin()
    assert status(a)["balance"] == 9
    if release_first:
        first.release()
    with app.state.sessions() as db:
        second.commit(db, True)
    first.release()
    assert status(a)["daily_remaining"] == 0
    assert status(a)["balance"] == 10


def test_profile_replaced_during_model_call(app, monkeypatch):
    from app.harness import invoke

    a = signup(app, "family")
    b = signup(app, "other")
    child_id = add_child(a)
    owner = b.get("/api/auth/me").json()["user"]["id"]
    original = invoke.ask_json

    async def replace_profile(*args, **kwargs):
        # 模拟旧库删档后复用同一编号。
        with app.state.sessions.begin() as db:
            db.delete(db.get(Child, child_id))
            db.flush()
            db.add(Child(id=child_id, user_id=owner, name="新档案", grade=7))
        return await original(*args, **kwargs)

    monkeypatch.setattr(invoke, "ask_json", replace_profile)
    r = a.post(f"/api/children/{child_id}/exercises", json={"kp_id": first_point(a, child_id)})
    assert r.status_code == 409
    assert status(a)["balance"] == 10
    with app.state.sessions() as db:
        assert db.scalar(select(Exercise.id)) is None
        assert db.scalar(select(DecisionLog.id)) is None


def test_cancel_while_reservation_waits_for_worker(app):
    from threading import Event

    a = signup(app, "family")
    uid = a.get("/api/auth/me").json()["user"]["id"]
    meter = quota.ReplyMeter(Request({"type": "http", "app": app, "headers": []}), uid)
    gate = Event()

    def queued():
        assert gate.wait(5)
        meter.begin()

    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(queued)
        meter.release()
        gate.set()
        worker.result()
    assert status(a)["balance"] == 10


def test_pending_retries_share_one_charge(app):
    a = signup(app, "family")
    ex = exercise(a, add_child(a))
    uid = a.get("/api/auth/me").json()["user"]["id"]
    request = Request({"type": "http", "app": app, "headers": [(b"idempotency-key", b"waiting")]})
    meter = quota.ReplyMeter(request, uid)
    meter.begin()
    path = f"/api/exercises/{ex}/hint"
    for _ in range(2):
        response = a.post(path, json={}, headers={"Idempotency-Key": "waiting"})
        assert response.status_code == 409 and response.headers["retry-after"] == "2"
    with app.state.sessions() as db:
        meter.commit(db, True)
    done = a.post(path, json={}, headers={"Idempotency-Key": "waiting"})
    assert done.status_code == 409 and "retry-after" not in done.headers
    assert status(a)["balance"] == 8


def test_stale_profile_cannot_modify_reused_id(app):
    from fastapi import HTTPException
    from app.deps import lock_profile

    a = signup(app, "family")
    b = signup(app, "other")
    child_id = add_child(a)
    with app.state.sessions() as db:
        old = db.get(Child, child_id)
        owner = db.get(User, old.user_id)
        new_id = db.scalar(select(User.id).where(User.account == "other"))
        db.expunge_all()
        db.rollback()
    assert a.delete(f"/api/children/{child_id}").is_success
    with app.state.sessions.begin() as db:
        db.add(Child(id=child_id, user_id=new_id, name="新档案", grade=7))
    with app.state.sessions() as db, pytest.raises(HTTPException) as exc:
        lock_profile(db, old, owner)
    assert exc.value.status_code == 409
    assert b.get("/api/children").json()[0]["name"] == "新档案"


def test_account_changed_before_redemption(app):
    a = signup(app, "family")
    b = signup(app, "other")
    code = issue(issuer(app))["code"]
    old_id = a.get("/api/auth/me").json()["user"]["id"]
    r = b.post("/api/quota/redeem", json={"code": code}, headers={"X-Account-Id": str(old_id)})
    assert r.status_code == 401
    assert status(b)["balance"] == 10
    assert redeem(a, code).json()["balance"] == 15


def test_upstream_error_keeps_provider_details_private(app, monkeypatch):
    client = signup(app, "family")
    child = add_child(client)
    app.state.model_override = OpenAICompatModel(
        ModelConfig(base_url="https://example.invalid", model="test"), allow_private=True
    )

    async def denied(*args, **kwargs):
        assert app.state.engine.pool.checkedout() == 0
        return httpx.Response(401, text="provider-private-error")

    monkeypatch.setattr(httpx.AsyncClient, "post", denied)
    r = client.post(f"/api/children/{child}/exercises", json={"kp_id": first_point(client, child)})
    assert r.status_code == 502 and "401" in r.text
    assert "provider-private-error" not in r.text
    logs = client.get(f"/api/children/{child}/decisions")
    assert logs.is_success and "provider-private-error" not in logs.text
    assert status(client)["balance"] == 10


def test_model_error_releases_reservation(app, monkeypatch):
    a = signup(app, "parent")
    child = add_child(a)
    path = f"/api/children/{child}/exercises"
    payload = {"kp_id": first_point(a, child)}
    headers = {"Idempotency-Key": "retry-after-error"}

    async def unavailable(*args, **kwargs):
        raise LLMError("测试失败")

    with monkeypatch.context() as patch:
        patch.setattr("app.harness.invoke.ask_json", unavailable)
        assert a.post(path, json=payload, headers=headers).status_code == 502
    assert status(a)["balance"] == 10
    assert a.post(path, json=payload, headers=headers).is_success
    assert status(a)["balance"] == 9

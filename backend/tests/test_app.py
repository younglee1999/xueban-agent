from __future__ import annotations

import asyncio
import io
import socket

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.routers import account
from app.config import Settings
from app.harness.practice import _brief
from app.llm import LLMError, MockModel, ensure_public_host
from app.llm.mock import _calc
from app.main import create_app


def make_settings(tmp_path, **overrides) -> Settings:
    values = dict(
        data_dir=tmp_path,
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        secret_key="test-secret",
        secure_cookie=False,
        session_days=1,
        allow_signup=True,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture(autouse=True)
def _reset_login_failures():
    account._failures.clear()
    yield
    account._failures.clear()


@pytest.fixture
def app(tmp_path):
    return create_app(make_settings(tmp_path), model_override=MockModel(seed=7))


def signup(app, account: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/auth/register", json={"account": account, "password": "password123"})
    assert response.status_code == 200, response.text
    return client


def add_child(client: TestClient, grade: int = 7) -> int:
    response = client.post("/api/children", json={"name": "小明", "grade": grade})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def first_point(client: TestClient, child_id: int, subject: str = "math", grade: int = 7) -> str:
    units = client.get(f"/api/children/{child_id}/map", params={"subject": subject, "grade": grade}).json()["units"]
    return units[0]["points"][0]["id"]


def test_site_identity_and_teaching_region(app):
    client = signup(app, "parent@example.com")
    assert app.title == "问号岛 · AI 辅助"
    assert f"<title>{app.title}</title>" in client.get("/").text
    curriculum = client.get("/api/curriculum").json()
    assert curriculum["region"] == ""
    library = app.state.curriculum
    assert {s["id"] for s in curriculum["subjects"]} == set(library.subjects)
    assert library.subjects["math"].region == "河南省"
    assert first_point(client, add_child(client))
    for subject in curriculum["subjects"]:
        assert subject["region"] == library.subjects[subject["id"]].region
        point = library.points_of(subject["id"], subject["grades"][0])[0]
        assert _brief(library, point).startswith("学段：")


def test_auth_flow(app):
    client = signup(app, "parent@example.com")
    assert client.get("/api/auth/me").json()["user"]["account"] == "parent@example.com"
    assert client.post("/api/auth/register", json={"account": "parent@example.com", "password": "password123"}).status_code == 409
    client.post("/api/auth/logout")
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/auth/login", json={"account": "parent@example.com", "password": "wrong-pass"}).status_code == 401
    assert client.post("/api/auth/login", json={"account": "parent@example.com", "password": "password123"}).status_code == 200


def test_requires_login(app):
    client = TestClient(app)
    assert client.get("/api/children").status_code == 401
    assert client.get("/api/curriculum").status_code == 401


def test_accounts_are_isolated(app):
    alice = signup(app, "alice")
    bob = signup(app, "bob")
    child_id = add_child(alice)
    kp_id = first_point(alice, child_id)
    exercise = alice.post(f"/api/children/{child_id}/exercises", json={"kp_id": kp_id}).json()

    assert bob.get("/api/children").json() == []
    assert bob.get(f"/api/children/{child_id}/today").status_code == 404
    assert bob.get(f"/api/children/{child_id}/report").status_code == 404
    assert bob.post(f"/api/children/{child_id}/exercises", json={"kp_id": kp_id}).status_code == 404
    assert bob.get(f"/api/exercises/{exercise['id']}").status_code == 404
    assert bob.post(f"/api/exercises/{exercise['id']}/answer", json={"answer": "1"}).status_code == 404
    assert bob.delete(f"/api/children/{child_id}").status_code == 404


def test_model_key_is_private(app):
    alice = signup(app, "alice")
    bob = signup(app, "bob")
    alice.put(
        "/api/settings/model",
        json={"base_url": "https://api.example.com/v1", "model": "demo", "api_key": "sk-secret-1234567890"},
    )
    shown = alice.get("/api/settings/model").json()
    assert shown["key_hint"].startswith("sk-") and "secret" not in shown["key_hint"]
    assert bob.get("/api/settings/model").json()["base_url"] == ""


def test_practice_flow(app):
    client = signup(app, "alice")
    child_id = add_child(client)
    kp_id = first_point(client, child_id)

    exercise = client.post(f"/api/children/{child_id}/exercises", json={"kp_id": kp_id, "difficulty": 2}).json()
    assert exercise["answer"] is None and exercise["check_note"]
    right = _calc(exercise["stem"])

    wrong = client.post(f"/api/exercises/{exercise['id']}/answer", json={"answer": "999999"}).json()
    assert wrong["result"]["verdict"] == "wrong"
    assert len(client.get(f"/api/children/{child_id}/mistakes").json()) == 1

    hint = client.post(f"/api/exercises/{exercise['id']}/hint", json={"level": 1}).json()
    assert hint["hint"]

    done = client.post(f"/api/exercises/{exercise['id']}/answer", json={"answer": right}).json()
    assert done["result"]["verdict"] == "correct"
    assert done["exercise"]["answer"] == right

    units = client.get(f"/api/children/{child_id}/map", params={"subject": "math", "grade": 7}).json()["units"]
    point = units[0]["points"][0]
    assert point["attempts"] == 2 and point["label"] != "未练"


def test_reveal_adds_mistake(app):
    client = signup(app, "alice")
    child_id = add_child(client)
    exercise = client.post(f"/api/children/{child_id}/exercises", json={"kp_id": first_point(client, child_id)}).json()
    shown = client.post(f"/api/exercises/{exercise['id']}/reveal").json()
    assert shown["answer"] and shown["finished"]
    mistakes = client.get(f"/api/children/{child_id}/mistakes").json()
    assert mistakes[0]["note"] == "没做出来，看了解答"
    review = client.post(f"/api/mistakes/{mistakes[0]['id']}/review").json()
    assert review["review_of"] == mistakes[0]["id"]


def test_ask_flow_with_cross_check(app):
    client = signup(app, "alice")
    child_id = add_child(client)
    created = client.post(f"/api/children/{child_id}/ask", data={"subject": "math", "text": "计算 12 + 30 = ?"}).json()
    thread = created["thread"]
    assert thread["status"] == "confirm"

    ready = client.put(f"/api/ask/{thread['id']}/confirm", json={"stem": thread["stem"]}).json()
    assert ready["status"] == "ready" and ready["check_state"] == "verified"
    assert ready["answer"] is None  # 孩子没做出来、没看解答之前不给答案

    chat = client.post(f"/api/ask/{thread['id']}/chat", json={"message": "我不会"}).json()
    assert chat["messages"][-1]["role"] == "tutor"

    result = client.post(f"/api/ask/{thread['id']}/answer", json={"answer": "42"}).json()
    assert result["result"]["verdict"] == "correct" and result["thread"]["answer"] == "42"


def test_parent_card(app):
    client = signup(app, "alice")
    child_id = add_child(client)
    assert client.post(f"/api/children/{child_id}/parent-cards", json={}).status_code == 400

    exercise = client.post(f"/api/children/{child_id}/exercises", json={"kp_id": first_point(client, child_id)}).json()
    client.post(f"/api/exercises/{exercise['id']}/answer", json={"answer": "999999"})

    card = client.post(f"/api/children/{child_id}/parent-cards", json={}).json()
    assert card["questions"] and card["explain"]
    answered = client.post(f"/api/parent-cards/{card['id']}/result", json={"result": "partial", "child_said": "说了一半"}).json()
    assert answered["result"] == "partial"
    report = client.get(f"/api/children/{child_id}/report").json()
    assert report["parent_cards"]["answered"] == 1


def test_model_url_cannot_point_to_private_network(app):
    client = signup(app, "alice")
    for url in ("http://127.0.0.1:11434/v1", "http://localhost:8000", "http://169.254.169.254/latest", "http://[::1]/v1", "http://10.0.0.8/v1", "ftp://api.example.com"):
        response = client.put("/api/settings/model", json={"base_url": url, "model": "m", "api_key": "k"})
        assert response.status_code == 422, url
    ok = client.put("/api/settings/model", json={"base_url": "https://api.example.com/v1", "model": "m", "api_key": "k"})
    assert ok.status_code == 200


def test_private_model_url_allowed_when_configured(tmp_path):
    app = create_app(make_settings(tmp_path, allow_private_model_url=True), model_override=MockModel(seed=7))
    client = signup(app, "alice")
    response = client.put("/api/settings/model", json={"base_url": "http://127.0.0.1:11434/v1", "model": "m", "api_key": "k"})
    assert response.status_code == 200


def test_domain_resolving_to_private_address_is_blocked(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))])
    with pytest.raises(LLMError):
        asyncio.run(ensure_public_host("https://evil.example.com/v1", False))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))])
    asyncio.run(ensure_public_host("https://api.example.com/v1", False))


def test_wrong_passwords_lock_only_that_source(app):
    signup(app, "alice")
    attacker = TestClient(app, client=("203.0.113.9", 50000))
    for _ in range(account.MAX_FAILURES):
        assert attacker.post("/api/auth/login", json={"account": "alice", "password": "bad-pass"}).status_code == 401
    assert attacker.post("/api/auth/login", json={"account": "alice", "password": "password123"}).status_code == 429
    parent = TestClient(app, client=("198.51.100.7", 50000))
    assert parent.post("/api/auth/login", json={"account": "alice", "password": "password123"}).status_code == 200


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 20), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def test_deleting_child_removes_photos(app, tmp_path):
    client = signup(app, "alice")
    child_id = add_child(client)
    created = client.post(
        f"/api/children/{child_id}/ask",
        data={"subject": "math", "text": "计算 1 + 2 = ?"},
        files={"image": ("q.png", _png(), "image/png")},
    )
    assert created.status_code == 200, created.text
    photos = list((tmp_path / "uploads").rglob("*.jpg"))
    assert len(photos) == 1
    assert client.delete(f"/api/children/{child_id}").status_code == 200
    assert not photos[0].exists()


class _DisagreeingModel(MockModel):
    """两次求解给出不同答案，并且“答案比对”这一步调用失败。"""

    def __init__(self) -> None:
        super().__init__(seed=1)
        self.solves = 0

    async def chat(self, task, messages, *, json_mode, temperature, context):
        if task == "judge":
            raise LLMError("比对接口超时")
        if task == "solver":
            self.solves += 1
            return f'{{"ok": true, "answer": "{40 + self.solves}", "steps": [], "key_idea": ""}}'
        return await super().chat(task, messages, json_mode=json_mode, temperature=temperature, context=context)


def test_confirm_survives_judge_failure(tmp_path):
    app = create_app(make_settings(tmp_path), model_override=_DisagreeingModel())
    client = signup(app, "alice")
    child_id = add_child(client)
    thread = client.post(f"/api/children/{child_id}/ask", data={"subject": "math", "text": "计算 12 + 30 = ?"}).json()["thread"]
    ready = client.put(f"/api/ask/{thread['id']}/confirm", json={"stem": thread["stem"]})
    assert ready.status_code == 200, ready.text
    assert ready.json()["check_state"] == "arbitrated"

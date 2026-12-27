from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from xueban.config import Settings
from xueban.llm import MockModel, _calc
from xueban.main import create_app


@pytest.fixture
def app(tmp_path):
    settings = Settings(
        data_dir=tmp_path,
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        secret_key="test-secret",
        secure_cookie=False,
        session_days=1,
        allow_signup=True,
    )
    return create_app(settings, model_override=MockModel(seed=7))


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

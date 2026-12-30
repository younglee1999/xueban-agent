from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.db import make_engine
from app.db.migrations import upgrade
from app.db.models import DecisionLog, LoginSession, User
from app.llm import MockModel
from app.main import create_app
from app.security import hash_password
from tests.test_app import add_child, first_point, make_settings, signup


@pytest.fixture
def app(tmp_path):
    app = create_app(make_settings(tmp_path))
    yield app
    app.state.engine.dispose()


def credentials(account):
    return {"account": account, "password": "test-pass-123"}


def login(app, account):
    client = TestClient(app)
    response = client.post("/api/auth/login", json=credentials(account))
    assert response.status_code == 200, response.text
    return client


def test_upgrade_preserves_parent_and_profile(tmp_path):
    settings = make_settings(tmp_path)
    engine = make_engine(settings.database_url)
    hashed = hash_password(credentials("legacy")["password"])
    with engine.begin() as db:
        db.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, account TEXT UNIQUE, "
                        "password_hash TEXT, display_name TEXT, created_at DATETIME)"))
        db.execute(text("INSERT INTO users VALUES (12, 'legacy', :hashed, '家长', CURRENT_TIMESTAMP)"),
                   {"hashed": hashed})
        db.execute(text("CREATE TABLE children (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users, "
                        "name TEXT, grade INTEGER, created_at DATETIME)"))
        db.execute(text("INSERT INTO children VALUES (4, 12, '小明', 7, CURRENT_TIMESTAMP)"))
    assert {"users.role", "users.can_issue"} <= set(upgrade(engine))
    assert upgrade(engine) == []
    engine.dispose()
    app = create_app(settings)
    parent = login(app, "legacy")
    user = parent.get("/api/auth/me").json()["user"]
    assert user["id"] == 12 and user["role"] == "parent" and user["can_issue"] is False
    profile = parent.get("/api/children").json()[0]
    assert profile["id"] == 4 and profile["has_login"] is False
    assert parent.post("/api/children/4/login", json=credentials("learner")).status_code == 200
    assert login(app, "learner").get("/api/children").json()[0]["id"] == 4
    app.state.engine.dispose()


def test_signup_only_creates_parents(app):
    client = TestClient(app)
    body = dict(credentials("Family"), role="institution", can_issue=True)
    user = client.post("/api/auth/register", json=body).json()["user"]
    assert user["role"] == "parent" and user["can_issue"] is False
    assert client.post("/api/auth/register", json=credentials("    ")).status_code == 422


def test_child_access_is_scoped_to_one_profile(app):
    parent = signup(app, "family")
    stranger = signup(app, "other")
    child_id, sibling = add_child(parent), add_child(parent)
    path = f"/api/children/{child_id}"
    data = dict(credentials("Learner"), role="institution", can_issue=True)
    assert stranger.post(path + "/login", json=data).status_code == 404
    assert parent.post(path + "/login", json=credentials("family")).status_code == 409
    assert parent.post(path + "/login", json=data).json()["has_login"] is True
    assert parent.post(path + "/login", json=credentials("replacement")).status_code == 409
    assert parent.post(f"/api/children/{sibling}/login", json=credentials(" learner ")).status_code == 409
    assert [c["has_login"] for c in parent.get("/api/children").json()] == [True, False]
    assert parent.get("/api/auth/me").json()["user"]["role"] == "parent"
    child = login(app, "learner")
    user = child.get("/api/auth/me").json()["user"]
    assert user["role"] == "child" and user["can_issue"] is False
    assert [c["id"] for c in child.get("/api/children").json()] == [child_id]
    assert child.get(f"/api/children/{sibling}/today").status_code == 404
    today = child.get(path + "/today")
    assert today.status_code == 200 and "pending_cards" not in today.json()
    assert "parent_cards" not in child.get(path + "/report").json()
    assert child.get(path + "/report").json()["child"]["id"] == child_id
    profile = {"name": "学生", "grade": 7}
    for method, endpoint, body in [
        ("POST", "/api/children", profile), ("PUT", path, profile), ("DELETE", path, None),
        ("POST", path + "/login", data), ("GET", "/api/settings/model", None),
        ("PUT", "/api/settings/model", {}), ("POST", "/api/settings/model/test", None),
        ("GET", path + "/parent-cards", None), ("POST", path + "/parent-cards", {}),
        ("POST", "/api/parent-cards/1/result", {"result": "yes"}), ("GET", path + "/decisions", None),
    ]:
        assert child.request(method, endpoint, json=body).status_code == 403, endpoint


def test_child_and_parent_share_learning_records_and_use_own_quota(app):
    app.state.model_override = MockModel(seed=7)
    parent = signup(app, "family")
    child_id, sibling = add_child(parent), add_child(parent)
    path = f"/api/children/{child_id}"
    assert parent.post(path + "/login", json=credentials("student")).is_success
    child = login(app, "student")
    uid = child.get("/api/auth/me").json()["user"]["id"]
    body = {"kp_id": first_point(child, child_id)}
    sibling_ex = parent.post(f"/api/children/{sibling}/exercises", json=body).json()["id"]
    assert child.get(f"/api/exercises/{sibling_ex}").status_code == 404
    assert child.post(f"/api/exercises/{sibling_ex}/answer", json={"answer": "1"}).status_code == 404
    parent_balance = parent.get("/api/quota").json()["balance"]
    child_balance = child.get("/api/quota").json()["balance"]
    exercise_id = child.post(path + "/exercises", json=body).json()["id"]
    assert child.get(f"/api/exercises/{exercise_id}").status_code == 200
    assert parent.get(f"/api/exercises/{exercise_id}").status_code == 200
    assert child.get("/api/quota").json()["balance"] == child_balance - 1
    assert parent.get("/api/quota").json()["balance"] == parent_balance
    with app.state.sessions() as db:
        assert set(db.scalars(select(DecisionLog.user_id).where(DecisionLog.child_id == child_id))) == {uid}


def test_child_uses_owner_model_and_own_identity(app):
    parent = signup(app, "family")
    child_id = add_child(parent)
    model = {"base_url": "https://example.invalid", "model": "demo", "api_key": "sample", "vision": False}
    assert parent.put("/api/settings/model", json=model).status_code == 200
    assert parent.post(f"/api/children/{child_id}/login", json=credentials("student")).status_code == 200
    child = login(app, "student")
    me = child.get("/api/auth/me").json()
    assert me["model_mode"] == "real" and me["vision"] is False and "sample" not in str(me)


def test_one_login_per_profile_under_concurrent_requests(app):
    parent = signup(app, "family")
    path = f"/api/children/{add_child(parent)}/login"
    accounts = ["one", "two"]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda name: parent.post(path, json=credentials(name)), accounts))
    assert sorted(r.status_code for r in results) == [200, 409]
    with app.state.sessions() as db:
        assert len(list(db.scalars(select(User).where(User.role == "child")))) == 1


def test_retired_login_loses_sessions_and_stays_reserved(app):
    parent = signup(app, "family")
    path = f"/api/children/{add_child(parent)}"
    data = credentials("learner")
    assert parent.post(path + "/login", json=data).status_code == 200
    child = login(app, "learner")
    uid = child.get("/api/auth/me").json()["user"]["id"]
    assert parent.delete(path).status_code == 200
    new_id = add_child(parent)
    assert child.get("/api/children").status_code == 401
    assert child.post("/api/auth/login", json=data).status_code == 401
    assert parent.post(f"/api/children/{new_id}/login", json=data).status_code == 409
    assert child.post("/api/auth/register", json=data).status_code == 409
    with app.state.sessions() as db:
        assert db.scalar(select(LoginSession).where(LoginSession.user_id == uid)) is None


def test_offline_institution_and_separate_issuer_permission(app, monkeypatch, capsys):
    from app import manage_accounts

    settings = app.state.settings
    monkeypatch.setenv("XUEBAN_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("XUEBAN_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("XUEBAN_SECRET_KEY", settings.secret_key)
    monkeypatch.setattr(manage_accounts, "getpass", lambda prompt: credentials("school")["password"])
    with pytest.raises(SystemExit):
        manage_accounts.main(["create-institution", "other", "--password", credentials("school")["password"]])
    manage_accounts.main(["create-institution", "School", "--name", "机构"])
    school = login(app, "school")
    user = school.get("/api/auth/me").json()["user"]
    assert user["role"] == "institution" and user["can_issue"] is False
    assert school.get("/api/quota/codes").status_code == 403
    family = signup(app, "family")
    child_id = add_child(school)
    assert family.get(f"/api/children/{child_id}/report").status_code == 404
    assert school.get(f"/api/children/{add_child(family)}/report").status_code == 404
    assert school.post(f"/api/children/{child_id}/login", json=credentials("student")).status_code == 200
    with pytest.raises(SystemExit):
        manage_accounts.main(["grant-issue", "family"])
    manage_accounts.main(["grant-issue", "school"])
    assert school.get("/api/auth/me").json()["user"]["can_issue"] is True
    assert school.get("/api/quota/codes").status_code == 200
    manage_accounts.main(["revoke-issue", "school"])
    assert school.get("/api/auth/me").json()["user"]["can_issue"] is False
    assert school.get("/api/quota/codes").status_code == 403
    captured = capsys.readouterr()
    assert credentials("school")["password"] not in captured.out + captured.err

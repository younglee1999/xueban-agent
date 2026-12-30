"""Student access and delegation to the two local classroom services."""

import asyncio
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.routers import creation


@pytest.fixture
def app(tmp_path, monkeypatch):
    for course in ("RHYTHM", "STUDIO"):
        monkeypatch.delenv(f"XUEBAN_{course}_PORT", raising=False)
    app = create_app(Settings(tmp_path, f"sqlite:///{tmp_path.as_posix()}/test.db", "test", False, 1, True))
    yield app
    app.state.engine.dispose()


def login(app, account="first"):
    client = TestClient(app)
    response = client.post("/api/auth/register", json={"account": account, "password": "password123"})
    assert response.status_code == 200
    return client


def open_class(client, course):
    page = client.get(f"/creation/{course}/")
    assert page.status_code == 200
    marker = re.search(r'const creationSession="([a-f0-9]+)"', page.text)[1]
    return {"X-Creation-Session": marker, "Origin": "http://testserver"}


@pytest.fixture
def classroom(monkeypatch):
    calls = []
    revoked = set()
    original = httpx.AsyncClient

    def handle(request):
        assert request.url.host == "127.0.0.1"
        assert not {"cookie", "authorization", "x-creation-session", "referer"} & set(request.headers)
        port = request.url.port
        course = {8860: "rhythm", 8787: "studio"}[port]
        path = request.url.path
        if request.method == "GET" and path == "/real":
            return httpx.Response(200, content=creation.page_file(course, True).read_bytes())
        calls.append(request)
        if request.method == "POST":
            assert request.headers["Origin"] == f"http://127.0.0.1:{port}"
            body = json.loads(request.content)
            if path.endswith("/join"):
                if body.get("code") != "STUDENT":
                    return httpx.Response(403, json={"error": "请检查加入码"})
                return httpx.Response(200, json={"token": "room-access", "game": False},
                                      headers={"Set-Cookie": "test=upstream"})
            if port in revoked:
                return httpx.Response(403, json={"error": "课堂已结束"})
            if path in ("/observe/withdraw", "/leave"):
                revoked.add(port)
            if path == "/real" and body.get("action") == "grant":
                assert body["token"] == "room-access"
                return httpx.Response(200, json={"token": "exercise-access"})
        return httpx.Response(200, json={"ok": True})

    def mock_client(**options):
        assert not options["trust_env"] and not options["follow_redirects"]
        return original(transport=httpx.MockTransport(handle), **options)

    monkeypatch.setattr(httpx, "AsyncClient", mock_client)
    return calls


@pytest.mark.parametrize("course,title", [("rhythm", "节奏游戏工作台"), ("studio", "星际创作室")])
def test_student_pages_require_login_and_preserve_exercise(app, course, title):
    root = f"/creation/{course}/"
    for path in ("", "real", "session"):
        assert TestClient(app).get(root + path).status_code == 401
    client = login(app)
    headers = open_class(client, course)
    page = client.get(root)
    assert title in page.text and root + "real" in page.text
    tag = re.search(r"<html\b[^>]*>", page.text)
    assert tag and f'data-classroom="{course}"' in tag[0]
    assert '<style id="classroom-theme">' in page.text
    assert "data-exercise" not in tag[0]
    assert "no-store" in page.headers["cache-control"]
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "单机" in page.text and "credentials:'omit'" not in page.text
    if course == "rhythm":
        assert "setAttribute('sandbox','allow-scripts')" in page.text
        assert "fetch(S.server" not in page.text and "老师服务的地址" not in page.text
    exercise = client.get(root + "real")
    tag = re.search(r"<html\b[^>]*>", exercise.text)
    assert tag and f'data-classroom="{course}"' in tag[0]
    assert 'data-exercise="true"' in tag[0]
    assert '<style id="classroom-theme">' in exercise.text
    assert "真实问题挑战" in exercise.text and "fetch('/real'" not in exercise.text
    assert client.get(root + "session", headers=headers).is_success
    client.post("/api/auth/logout")
    assert client.get(root).status_code == 401
    assert client.get(root + "session", headers=headers).status_code == 401


@pytest.mark.parametrize("course,join,update", [
    ("rhythm", "observe/join", "observe/event"), ("studio", "join", "state"),
])
def test_class_and_exercise_grants_are_scoped(app, classroom, course, join, update):
    root = f"/creation/{course}/"
    client = login(app)
    headers = open_class(client, course)
    body = {"code": "STUDENT", "yes": True, "seat": "1", "game": False, "cloud": False}
    joined = client.post(root + join, headers={**headers, "Authorization": "redacted"}, json=body)
    assert joined.is_success and "room-access" not in joined.text and "set-cookie" not in joined.headers
    assert json.loads(classroom[-1].content) == body
    token = joined.json()["token"]
    assert client.post(root + update, headers=headers, json={"token": token}).is_success
    assert json.loads(classroom[-1].content) == {"token": "room-access"}
    grant = client.post(root + "real", headers=headers, json={"action": "grant", "lesson": 1, "token": token})
    assert grant.is_success and "exercise-access" not in grant.text
    exercise = grant.json()["token"]
    assert client.post(root + "real", headers=headers,
                       json={"action": "status", "lesson": 1, "token": exercise}).is_success
    assert json.loads(classroom[-1].content)["token"] == "exercise-access"
    count = len(classroom)
    other = login(app, "second")
    for who, key, value in [(other, headers, token), (other, open_class(other, course), token),
                            (client, headers, exercise), (client, headers, "room-access")]:
        assert who.post(root + update, headers=key, json={"token": value}).status_code in (401, 403)
    second = "studio" if course == "rhythm" else "rhythm"
    assert client.post(f"/creation/{second}/ai", headers=open_class(client, second),
                       json={"token": token}).status_code == 403
    assert len(classroom) == count
    leave = "observe/withdraw" if course == "rhythm" else "leave"
    assert client.post(root + leave, headers=headers, json={"token": token}).is_success
    for path, credentials in [(update, {"token": token}), ("real", {"action": "status", "token": exercise})]:
        replay = client.post(root + path, headers=headers, json=credentials)
        assert replay.status_code == 403 and "no-store" in replay.headers["cache-control"]


def test_restrict_paths_origins_payloads_and_files(app, classroom):
    client = login(app)
    headers = open_class(client, "studio")
    for path in ("teacher", "老师服务.py", "教师看板.html", "配置.json", "observe/join",
                 "join/extra", "join%3Fteacher", "load", "save", "real/teacher"):
        url = "/creation/studio/" + path
        assert client.get(url, headers=headers).status_code == 404
        assert client.post(url, headers=headers, json={}).status_code == 404
    url = "/creation/studio/join"
    assert client.post(url, headers={**headers, "Origin": "null"}, json={}).status_code == 403
    assert client.post(url, headers=headers, json={"code": "a"*8192}).status_code == 413
    assert client.post(url, headers=headers, content="data").status_code == 415
    assert client.post(url, headers={**headers, "Content-Type": "application/json"},
                       content='{"a":1,"a":2}').status_code == 400
    assert client.post("/creation/rhythm/join", headers=open_class(client, "rhythm"), json={}).status_code == 404
    assert client.post("/creation/studio/real", headers=headers, json={"action": "review"}).status_code == 403
    assert not classroom


def test_work_save_requires_opt_in_and_separates_accounts(app, classroom):
    url = "/creation/rhythm/"
    values = []
    for account in ("first", "second"):
        client = login(app, account)
        headers = open_class(client, "rhythm")
        assert client.get(url + "load?nick=student", headers=headers).status_code == 403
        headers["X-Work-Key"] = "ab" * 24
        assert client.post(url + "save", headers=headers, json={"昵称": "student", "存档": {}}).is_success
        forged = {**headers, "X-Forwarded-Host": "invalid.example", "X-User-Id": "1",
                  "Authorization": "Bearer ignored"}
        assert client.get(url + "load?nick=student&user_id=1&extra=discard", headers=forged).is_success
        save, load = classroom[-2:]
        assert "X-Forwarded-Host" not in load.headers and "X-User-Id" not in load.headers
        assert dict(load.url.params) == {"nick": "student"}
        key = load.headers["X-Work-Key"]
        assert key == save.headers["X-Work-Key"] != headers["X-Work-Key"]
        assert re.fullmatch("[0-9a-f]{48}", key)
        values.append(key)
    assert values[0] != values[1]


@pytest.mark.parametrize("error", ["offline", "redirect", "wrong_service"])
def test_classroom_unavailable_keeps_workbench_local(app, monkeypatch, error):
    client = login(app)
    headers = open_class(client, "studio")

    async def fail(self, request, **kwargs):
        assert request.method == "GET"
        if error == "offline":
            raise httpx.ConnectError("offline")
        if error == "redirect":
            return httpx.Response(302, headers={"Location": "https://invalid.example/"})
        return httpx.Response(200, content=b"unrelated service")

    monkeypatch.setattr(httpx.AsyncClient, "send", fail)
    response = client.post("/creation/studio/join", headers=headers, json={"code": "STUDENT"})
    assert response.status_code == 503 and "单机" in response.json()["error"]
    assert "location" not in response.headers
    assert client.get("/creation/studio/").is_success


def test_logout_releases_only_this_login_and_preserves_class_records(app, monkeypatch):
    calls = []
    occupied = {}
    attempts = []
    original = httpx.AsyncClient

    def handle(request):
        calls.append(request.url.path)
        assert request.url.host == "127.0.0.1" and request.url.port == 8787
        assert not {"cookie", "authorization", "x-creation-session"} & set(request.headers)
        if request.url.path == "/real":
            return httpx.Response(200, content=creation.page_file("studio", True).read_bytes())
        assert request.method == "POST"
        assert request.headers["origin"] == "http://127.0.0.1:8787"
        body = json.loads(request.content)
        if request.url.path == "/join":
            if body["seat"] in occupied:
                return httpx.Response(409, json={"error": "该座位已有人"})
            token = f"student-{len(calls)}"
            occupied[body["seat"]] = token
            return httpx.Response(200, json={"token": token})
        assert request.url.path == "/leave" and set(body) == {"token"}
        attempts.append(body["token"])
        for seat, token in list(occupied.items()):
            if token == body["token"]:
                del occupied[seat]
                return httpx.Response(200, json={"ok": True})
        return httpx.Response(403, json={"error": "座位已失效"})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **opts: original(transport=httpx.MockTransport(handle), **opts))
    first = login(app)
    second = TestClient(app)
    assert second.post("/api/auth/login", json={"account": "first", "password": "password123"}).is_success
    third = login(app, "other")

    def join(client, seat):
        return client.post("/creation/studio/join", headers=open_class(client, "studio"),
                           json={"code": "STUDENT", "seat": seat})

    assert join(first, "1").is_success
    assert join(first, "2").is_success
    assert join(second, "3").is_success
    assert join(third, "1").status_code == 409
    before = len(calls)
    assert third.post("/api/auth/logout", json={"seat": "1", "token": occupied["1"]}).is_success
    assert len(calls) == before
    own_tokens = {occupied["1"], occupied["2"]}
    assert first.post("/api/auth/logout", json={"seat": "3", "token": occupied["3"]}).is_success
    assert set(attempts) == own_tokens and set(occupied) == {"3"}
    assert first.get("/creation/studio/").status_code == 401
    assert first.post("/api/auth/logout").is_success
    assert len(attempts) == 2
    joined = join(second, "1")
    assert joined.is_success
    assert second.post("/creation/studio/leave", headers=open_class(second, "studio"),
                       json={"token": joined.json()["token"]}).is_success
    assert second.post("/api/auth/logout").is_success
    assert len(attempts) == 4 and not occupied


def test_logout_still_succeeds_after_classroom_disconnect(app, classroom, monkeypatch):
    client = login(app)
    headers = open_class(client, "studio")
    assert client.post("/creation/studio/join", headers=headers, json={"code": "STUDENT", "seat": "1"}).is_success
    attempts = []

    async def offline(self, request, **kwargs):
        attempts.append(request.url.path)
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx.MockTransport, "handle_async_request", offline)
    assert client.post("/api/auth/logout").is_success
    assert attempts == ["/real"]
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/creation/studio/").status_code == 401


def test_logout_while_join_is_in_flight_releases_new_seat(app, classroom, monkeypatch):
    client = login(app)
    handle = httpx.MockTransport.handle_async_request

    async def accept_then_logout(transport, request):
        response = await handle(transport, request)
        if request.url.path == "/join":
            logout = await asyncio.to_thread(client.post, "/api/auth/logout")
            assert logout.is_success
        return response

    monkeypatch.setattr(httpx.MockTransport, "handle_async_request", accept_then_logout)
    response = client.post("/creation/studio/join", headers=open_class(client, "studio"),
                           json={"code": "STUDENT", "seat": "1"})
    assert response.status_code == 409 and "token" not in response.json()
    assert [call.url.path for call in classroom] == ["/join", "/leave"]
    assert json.loads(classroom[-1].content) == {"token": "room-access"}

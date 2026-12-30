"""Serve the student workbenches and their authenticated local classroom endpoints."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import Column, ForeignKey, String, Table, delete
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import ROOT
from app.db import Base
from app.db.models import User
from app.deps import COOKIE_NAME, current_user, get_db
from app.security import token_digest

router = APIRouter(prefix="/creation", include_in_schema=False)
COURSES = {"rhythm": ("节奏游戏体验课", 8860), "studio": ("AI创作正式课", 8787)}
STUDENT_POST = {
    "rhythm": {"observe/join", "observe/beat", "observe/event", "observe/withdraw", "observe/leave", "ai", "save", "real"},
    "studio": {"join", "leave", "state", "event", "ai", "coach", "dialogue", "answer", "cancel", "real"},
}
EXERCISE_ACTIONS = ("grant", "status", "ask", "submit", "poll", "cancel", "end")
HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
           "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff"}
OFFLINE = "课堂服务未连接。可以先单机创作、下载作品，或请老师检查课堂服务。"

# Only the sealed student grants live as long as the login. The classroom owns the records.
_studio_seats = Table(
    "studio_seats", Base.metadata,
    Column("login_digest", ForeignKey("login_sessions.token_digest", ondelete="CASCADE"), primary_key=True),
    Column("ticket", String(512), primary_key=True),
)


def page_file(course: str, exercise: bool) -> Path:
    if course not in COURSES:
        raise HTTPException(404)
    directory = ROOT.parent / "项目一" / COURSES[course][0]
    return directory / ("真实问题.html" if exercise else "学生工作台.html")


def _tag(request: Request, material: str) -> str:
    secret = request.app.state.settings.secret_key.encode()
    return hmac.new(secret, material.encode(), hashlib.sha256).hexdigest()


def _marker(request: Request, course: str) -> str:
    return _tag(request, f"creation/{course}/{request.cookies[COOKIE_NAME]}")


# The source files also run standalone. Scope their requests and browser storage here.
_BRIDGE = """
<script>
const creationSession="__SESSION__";
async function classFetch(path,options={}) {
  const headers=new Headers(options.headers);
  headers.set('X-Creation-Session',creationSession);
  const response=await fetch('/creation/__COURSE__'+path,
    {...options,headers,credentials:'same-origin',redirect:'error',cache:'no-store'});
  if(response.status===401){
    document.documentElement.hidden=true;
    addEventListener('beforeunload',e=>e.stopImmediatePropagation(),true);
    addEventListener('pagehide',e=>e.stopImmediatePropagation(),true);
    try{
      for(const name of ['studioSession','studioDraft','studioDialogueWait'])
        sessionStorage.removeItem(creationSession+'.'+name);
    }catch{}
    location.replace('/');
  }
  return response;
}
function checkLogin(){classFetch('/session').catch(()=>{})}
addEventListener('pageshow',checkLogin);
addEventListener('focus',checkLogin);
setInterval(checkLogin,15000);
</script>
"""


def _render(request: Request, course: str, exercise: bool, user: User) -> Response:
    try:
        html = page_file(course, exercise).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return HTMLResponse("课程材料暂不可用，请联系老师。", status_code=503, headers=HEADERS)
    marker = _marker(request, course)
    bridge = _BRIDGE.replace("__SESSION__", marker).replace("__COURSE__", course)
    html = html.replace("fetch(S.server+", "classFetch(").replace("fetch('/", "classFetch('/")
    html = html.replace("credentials:'omit'", "credentials:'same-origin'")
    html = html.replace("hosted?'/real'", f"hosted?'/creation/{course}/real'")
    for name in ("studioSession", "studioDraft", "studioDialogueWait"):
        html = html.replace(f"'{name}'", f"'{marker}.{name}'")
    sandbox_game = course == "rhythm" and not exercise
    if sandbox_game:
        prefix = _tag(request, f"rhythm/storage/{user.id}")
        html = html.replace("'rhythm.work.'", f"'rhythm.work.{prefix}.'")
        html = html.replace("老师设置</", "作品设置</")
        html = html.replace("'/load?nick='+encodeURIComponent(S.nick)", "'/load?nick=stored'")
        html = re.sub(r'<label class="field"><span>老师服务的地址</span>.*?</label>',
                      '<input id="srv" type="hidden" value="${location.origin}">', html)
        html = html.replace("请检查加入码和连接，或让老师重新发码。", "请检查加入码和连接。课堂未开启时可先单机创作。")
        html = html.replace("else askLoad()", "else if(S.online)askLoad();else{workKey='';e.target.checked=false;"
                            "alert('课堂未连接，请先下载作品到自己的电脑。')}")
    try:
        css = (ROOT / "frontend" / "creation-class.css").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        css = ""
    if css:
        attrs = f'data-classroom="{course}"'
        if exercise:
            attrs += ' data-exercise="true"'
        html = html.replace("<html", f"<html {attrs}", 1)
        bridge += f'<style id="classroom-theme">{css}</style>'
    html = html.replace("</head>", bridge + "</head>", 1)
    policy = ("default-src 'none'; style-src 'unsafe-inline'; connect-src 'self'; "
              "img-src blob: data:; media-src blob: data:; frame-ancestors 'none'; "
              "base-uri 'none'; form-action 'none'; script-src-attr 'none'; script-src 'unsafe-inline'")
    if sandbox_game:
        # The existing engine checks code syntax and runs the game inside a sandboxed srcdoc.
        policy += " 'unsafe-eval'; frame-src 'self'"
    return HTMLResponse(html, headers={**HEADERS, "Content-Security-Policy": policy})


@router.get("/{course}/")
def workbench(request: Request, course: str, user: User = Depends(current_user)):
    return _render(request, course, False, user)


@router.get("/{course}/real")
def exercise(request: Request, course: str, user: User = Depends(current_user)):
    return _render(request, course, True, user)


def _unique(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


async def _read_body(request: Request, limit: int) -> dict:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise HTTPException(413)
        raw.extend(chunk)
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise HTTPException(400) from None
    if not isinstance(data, dict):
        raise HTTPException(400)
    return data


def _error(message: str, status: int) -> Response:
    return JSONResponse({"error": message, "错误": message}, status_code=status, headers=HEADERS)


async def _send(course: str, method: str, action: str, payload: dict | None,
                headers: dict, params: dict) -> tuple[int, dict]:
    try:
        port = int(os.getenv(f"XUEBAN_{course.upper()}_PORT", str(COURSES[course][1])))
        if not 1024 <= port <= 65535:
            raise ValueError
        origin = f"http://127.0.0.1:{port}"
        timeout = 145 if action == "ai" and course == "rhythm" else 25
        async with httpx.AsyncClient(base_url=origin, trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(timeout, connect=1)) as client:
            # A busy port may be another service. Check its student-only page before sending data.
            probe = await client.get("/real", timeout=2)
            if probe.status_code != 200 or probe.content != page_file(course, True).read_bytes():
                raise ValueError
            client.cookies.clear()
            response = await client.request(method, "/" + action, params=params, json=payload,
                                            headers={"Origin": origin, **headers})
        if response.status_code not in (200, 400, 403, 404, 409, 429):
            raise ValueError
        if response.headers.get("content-type", "").split(";")[0] != "application/json":
            raise ValueError
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError
        return response.status_code, result
    except (httpx.HTTPError, OSError, ValueError, RecursionError):
        return 503, {"error": OFFLINE, "错误": OFFLINE}


def _open_ticket(request: Request, marker: str, scope: str, ticket: object) -> str:
    if not isinstance(ticket, str) or not ticket.isascii():
        return ""
    prefix = f"creation/{marker}/{scope}/"
    plain = request.app.state.keybox.open(ticket)
    return plain[len(prefix):] if plain.startswith(prefix) else ""


def _record_seat(request: Request, ticket: str, joined: bool) -> None:
    digest = token_digest(request.cookies[COOKIE_NAME])
    with request.app.state.sessions.begin() as db:
        if joined:
            db.execute(_studio_seats.insert().values(login_digest=digest, ticket=ticket))
        else:
            db.execute(delete(_studio_seats).where(_studio_seats.c.login_digest == digest,
                                                   _studio_seats.c.ticket == ticket))


def pop_studio_seats(request: Request, db: Session) -> list[str]:
    digest = token_digest(request.cookies[COOKIE_NAME])
    tickets = db.scalars(delete(_studio_seats).where(_studio_seats.c.login_digest == digest)
                         .returning(_studio_seats.c.ticket))
    marker = _marker(request, "studio")
    return [token for ticket in tickets if (token := _open_ticket(request, marker, "class", ticket))]


async def leave_studio(tokens: list[str]) -> None:
    try:
        async with asyncio.timeout(3):
            await asyncio.gather(*(_send("studio", "POST", "leave", {"token": token}, {}, {})
                                   for token in tokens), return_exceptions=True)
    except TimeoutError:
        pass


@router.api_route("/{course}/{action:path}", methods=["GET", "POST"])
async def classroom(
    request: Request, course: str, action: str,
    user: User = Depends(current_user), db: Session = Depends(get_db),
):
    # Release the read-only authentication connection before waiting for the class service.
    db.commit()
    if course not in COURSES:
        raise HTTPException(404)
    allowed = STUDENT_POST[course] if request.method == "POST" else (
        {"ping", "load", "session"} if course == "rhythm" else {"session"})
    if action not in allowed:
        raise HTTPException(404)
    marker = _marker(request, course)
    if request.headers.get("X-Creation-Session") != marker:
        return _error("登录已更换，请重新进入课程。", 401)
    if action == "session":
        return Response(status_code=204, headers=HEADERS)
    headers, params = {}, {}
    if action in ("save", "load"):
        key = request.headers.get("X-Work-Key", "")
        if not re.fullmatch("[0-9a-f]{48}", key):
            return _error("请先开启作品存档。", 403)
        headers["X-Work-Key"] = _tag(request, f"rhythm/work/{user.id}/{key}")[:48]
        if action == "load":
            params["nick"] = request.query_params.get("nick", "")
    payload = None
    ticket = None
    if request.method == "POST":
        if request.headers.getlist("origin") != [f"{request.url.scheme}://{request.url.netloc}"]:
            raise HTTPException(403)
        limit = 8192 if course == "studio" or action == "real" else (
            4096 if action.startswith("observe/") else 20_000_000)
        payload = await _read_body(request, limit)
        if action == "real" and payload.get("action") not in EXERCISE_ACTIONS:
            raise HTTPException(403)
        if action not in ("join", "observe/join", "save"):
            exercise_token = action == "real" and payload["action"] != "grant"
            ticket = payload.get("token")
            plain = _open_ticket(request, marker, "exercise" if exercise_token else "class", ticket)
            if not plain:
                return _error("课堂授权已失效，请重新加入。", 403)
            payload["token"] = plain
    status, result = await _send(course, request.method, action, payload, headers, params)
    if "token" in result:
        token = result["token"]
        if not isinstance(token, str) or not 1 <= len(token) <= 128:
            return _error(OFFLINE, 503)
        scope = "exercise" if action == "real" else "class"
        result["token"] = request.app.state.keybox.seal(f"creation/{marker}/{scope}/{token}")
        if course == "studio" and action == "join" and status == 200:
            try:
                await run_in_threadpool(_record_seat, request, result["token"], True)
            except SQLAlchemyError:
                # Logout may have removed the login while the teacher accepted this join.
                await leave_studio([token])
                return _error("未能保留课堂座位，请重新登录后加入。", 409)
    if course == "studio" and action == "leave" and (result.get("ok") is True or status == 403):
        await run_in_threadpool(_record_seat, request, ticket, False)
    return JSONResponse(result, status_code=status, headers=HEADERS)

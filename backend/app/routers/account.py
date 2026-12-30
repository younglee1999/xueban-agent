"""账号（注册、登录、退出）与每个账号自己的模型设置。"""

from __future__ import annotations

import time
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.deps import COOKIE_NAME, active_user, chat_model, current_user, get_db, manager_user, model_config
from app.agents import roles
from app.harness.invoke import Harness
from app.llm import LLMError, OpenAICompatModel, model_url_problem
from app.db.models import LoginSession, ModelSetting, User, utcnow
from app.routers.creation import leave_studio, pop_studio_seats
from app.security import hash_password, mask_key, new_token, token_digest, verify_password

router = APIRouter(prefix="/api", tags=["account"])

# 密码错误计数按“来源 IP + 账号”统计，别人无法靠故意输错锁住某位家长的账号；
# 同一 IP 对所有账号的错误总数另有上限，防止换着账号试密码。
MAX_FAILURES = 5
MAX_IP_FAILURES = 30
LOCK_SECONDS = 600
_MAX_TRACKED = 10000
_failures: dict[tuple[str, ...], list[float]] = {}

MODEL_PRESETS = [
    {"name": "DeepSeek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "vision": False},
    {"name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4v-flash", "vision": True},
    {"name": "通义千问", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-vl-plus", "vision": True},
]


class NewCredentials(BaseModel):
    account: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=8, max_length=128, repr=False)

    @field_validator("account", mode="before")
    @classmethod
    def normalize_account(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


class Register(NewCredentials):
    name: str = Field(default="", max_length=40)


class Login(BaseModel):
    account: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)


class ModelIn(BaseModel):
    base_url: str = Field(default="", max_length=300)
    model: str = Field(default="", max_length=100)
    api_key: str | None = Field(default=None, max_length=300)  # None 表示不修改
    vision: bool = True


def _start_session(request: Request, response: Response, db: Session, user: User) -> None:
    settings = request.app.state.settings
    token = new_token()
    db.execute(delete(LoginSession).where(LoginSession.expires_at < utcnow()))
    db.add(
        LoginSession(
            token_digest=token_digest(token),
            user_id=user.id,
            expires_at=utcnow() + timedelta(days=settings.session_days),
        )
    )
    db.commit()
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=settings.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=settings.secure_cookie,
        path="/",
    )


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _recent(key: tuple[str, ...], now: float) -> list[float]:
    recent = [t for t in _failures.get(key, []) if now - t < LOCK_SECONDS]
    if recent:
        _failures[key] = recent
    else:
        _failures.pop(key, None)
    return recent


def _locked(ip: str, account: str) -> bool:
    now = time.time()
    return (
        len(_recent(("account", ip, account), now)) >= MAX_FAILURES
        or len(_recent(("ip", ip), now)) >= MAX_IP_FAILURES
    )


def _record_failure(ip: str, account: str) -> None:
    now = time.time()
    if len(_failures) > _MAX_TRACKED:
        for key in list(_failures):
            _recent(key, now)
    for key in (("account", ip, account), ("ip", ip)):
        _failures.setdefault(key, []).append(now)


def _me(request: Request, db: Session, user: User) -> dict:
    model = chat_model(request, db, user)
    return {
        "user": {
            "id": user.id,
            "account": user.account,
            "name": user.profile.name if user.role == "child" else user.display_name or user.account,
            "role": user.role,
            "can_issue": user.can_issue,
        },
        "model_mode": "mock" if model.is_mock else "real",
        "vision": bool(model.vision),
    }


@router.post("/auth/register")
def register(body: Register, request: Request, response: Response, db: Session = Depends(get_db)):
    if not request.app.state.settings.allow_signup:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "暂未开放注册")
    account = body.account
    if db.scalar(select(User).where(User.account == account)):
        raise HTTPException(status.HTTP_409_CONFLICT, "这个账号已经注册过了")
    user = User(account=account, password_hash=hash_password(body.password), display_name=body.name.strip())
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        # 两个请求同时注册同一个账号：唯一约束兜底。
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "这个账号已经注册过了") from None
    _start_session(request, response, db, user)
    return _me(request, db, user)


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response, db: Session = Depends(get_db)):
    account = body.account.strip().lower()
    ip = _client_ip(request)
    if _locked(ip, account):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "密码错误次数太多，请 10 分钟后再试")
    user = db.scalar(select(User).where(User.account == account))
    if user is None or not verify_password(body.password, user.password_hash) or not active_user(user):
        _record_failure(ip, account)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "账号或密码不正确")
    _failures.pop(("account", ip, account), None)
    _start_session(request, response, db, user)
    return _me(request, db, user)


@router.post("/auth/logout")
def logout(request: Request, response: Response, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        row = db.scalar(select(LoginSession).where(LoginSession.token_digest == token_digest(token)).with_for_update())
        if row is not None:
            seats = pop_studio_seats(request, db)
            db.delete(row)
            db.commit()
            if seats:
                background_tasks.add_task(leave_studio, seats)
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/auth/me")
def me(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return _me(request, db, user)


@router.get("/settings/model")
def get_model(request: Request, db: Session = Depends(get_db), user: User = Depends(manager_user)):
    config = model_config(request, db, user)
    return {
        "base_url": config.base_url,
        "model": config.model,
        "key_hint": mask_key(config.api_key),
        "vision": config.vision,
        "ready": config.ready,
        "presets": MODEL_PRESETS,
    }


@router.put("/settings/model")
def put_model(
    body: ModelIn, request: Request, db: Session = Depends(get_db), user: User = Depends(manager_user)
):
    if body.base_url.strip():
        problem = model_url_problem(body.base_url.strip(), request.app.state.settings.allow_private_model_url)
        if problem:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, problem)
    row = db.get(ModelSetting, user.id)
    if row is None:
        row = ModelSetting(user_id=user.id)
        db.add(row)
    row.base_url = body.base_url.strip()
    row.model = body.model.strip()
    row.vision = body.vision
    if body.api_key is not None:
        row.api_key_enc = request.app.state.keybox.seal(body.api_key.strip())
    db.commit()
    return get_model(request, db, user)


@router.post("/settings/model/test")
async def test_model(request: Request, db: Session = Depends(get_db), user: User = Depends(manager_user)):
    config = model_config(request, db, user)
    if not config.ready:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请先填写接口地址、模型名和密钥")
    started = time.perf_counter()
    model = OpenAICompatModel(config, timeout=60, allow_private=request.app.state.settings.allow_private_model_url)
    try:
        await Harness(model, request.app.state.sessions, user_id=user.id).call(roles.PING, "测试连接")
    except LLMError as error:
        return {"ok": False, "message": str(error)}
    return {"ok": True, "message": f"连接成功，用时 {time.perf_counter() - started:.1f} 秒"}

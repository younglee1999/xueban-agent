"""接口公用的依赖：数据库会话、当前登录用户、资源归属校验、当前用户的模型和调用入口。"""

from __future__ import annotations

from typing import TypeVar

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.llm import ChatModel, MockModel, ModelConfig, OpenAICompatModel
from app.db.models import Child, ChildLogin, LoginSession, ModelSetting, User, utcnow
from app.harness.invoke import Harness
from app.quota import ReplyMeter
from app.security import token_digest

COOKIE_NAME = "xueban_session"

T = TypeVar("T")


def get_db(request: Request):
    db = request.app.state.sessions()
    try:
        yield db
    finally:
        db.close()
        if meter := db.info.get("reply_meter"):
            meter.release()


def active_user(user: User) -> bool:
    return user.role in {"parent", "institution"} or (user.role == "child" and user.profile is not None)


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "请先登录")
    row = db.scalar(select(LoginSession).where(LoginSession.token_digest == token_digest(token)))
    if row is None or row.expires_at < utcnow():
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "登录已过期，请重新登录")
    user = db.get(User, row.user_id)
    if user is None or not active_user(user):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "请先登录")
    expected = request.headers.get("X-Account-Id")
    if expected is not None and expected != str(user.id):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "登录账号已变更")
    return user


def manager_user(user: User = Depends(current_user)) -> User:
    if user.role not in {"parent", "institution"}:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "请使用家长或机构账号")
    return user


def issuer_user(user: User = Depends(current_user)) -> User:
    if user.role != "institution" or not user.can_issue:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "当前账号没有发码权限")
    return user


def _can_access(child: Child, user: User) -> bool:
    if user.role == "child":
        return user.profile is not None and user.profile.id == child.id
    return user.role in {"parent", "institution"} and child.user_id == user.id


def lock_profile(db: Session, child: Child, user: User) -> None:
    """在写入事务内核实原档案，防止旧库删档后复用编号。"""
    owner = child.user_id if user.role == "child" else user.id
    with db.no_autoflush:
        identity = db.execute(
            update(Child).where(Child.id == child.id, Child.user_id == owner).values(id=Child.id)
            .returning(Child.user_id, Child.created_at)
        ).first()
        if identity != (child.user_id, child.created_at) or (user.role == "child" and db.scalar(
            select(ChildLogin.user_id).where(ChildLogin.child_id == child.id)
        ) != user.id):
            raise HTTPException(409, "学习档案已变更，请刷新后再试")


def own_child(db: Session, child_id: int, user: User) -> Child:
    """孩子必须属于当前账号；不属于时一律按“不存在”处理，不暴露别人的数据是否存在。"""
    child = db.get(Child, child_id)
    if child is None or not _can_access(child, user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有找到这个孩子的档案")
    return child


def own_record(db: Session, model: type[T], record_id: int, user: User) -> tuple[T, Child]:
    """挂在孩子上的任意记录（练习、错题、提问、提问卡），校验归属后返回记录和孩子。"""
    row = db.get(model, record_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有找到这条记录")
    child = db.get(Child, row.child_id)  # type: ignore[attr-defined]
    if child is None or not _can_access(child, user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有找到这条记录")
    return row, child


def model_config(request: Request, db: Session, user: User) -> ModelConfig:
    owner_id = user.profile.user_id if user.role == "child" else user.id
    row = db.get(ModelSetting, owner_id)
    if row is None:
        return ModelConfig()
    return ModelConfig(
        base_url=row.base_url,
        model=row.model,
        api_key=request.app.state.keybox.open(row.api_key_enc),
        vision=row.vision,
    )


def chat_model(request: Request, db: Session, user: User) -> ChatModel:
    override = getattr(request.app.state, "model_override", None)
    if override is not None:
        return override
    config = model_config(request, db, user)
    if not config.ready:
        return MockModel()
    return OpenAICompatModel(config, allow_private=request.app.state.settings.allow_private_model_url)


def harness(request: Request, db: Session, user: User, child: Child | None = None) -> Harness:
    """组一个绑定了当前账号、孩子和模型的调用入口。业务流程里所有模型调用都走它。"""
    def verify_profile(session: Session) -> None:
        if child is not None:
            lock_profile(session, child, user)

    meter = ReplyMeter(request, user.id)
    db.info["reply_meter"] = meter
    return Harness(
        chat_model(request, db, user),
        request.app.state.sessions,
        user_id=user.id,
        meter=meter,
        read_session=db,
        verify_profile=verify_profile,
        child_id=child.id if child is not None else None,
    )

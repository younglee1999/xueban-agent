"""接口公用的依赖：数据库会话、当前登录用户、资源归属校验、当前用户的模型和调用入口。"""

from __future__ import annotations

from typing import TypeVar

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm import ChatModel, MockModel, ModelConfig, OpenAICompatModel
from app.db.models import Child, LoginSession, ModelSetting, User, utcnow
from app.harness.invoke import Harness
from app.security import token_digest

COOKIE_NAME = "xueban_session"

T = TypeVar("T")


def get_db(request: Request):
    db = request.app.state.sessions()
    try:
        yield db
    finally:
        db.close()


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "请先登录")
    row = db.scalar(select(LoginSession).where(LoginSession.token_digest == token_digest(token)))
    if row is None or row.expires_at < utcnow():
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "登录已过期，请重新登录")
    user = db.get(User, row.user_id)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "请先登录")
    return user


def own_child(db: Session, child_id: int, user: User) -> Child:
    """孩子必须属于当前账号；不属于时一律按“不存在”处理，不暴露别人的数据是否存在。"""
    child = db.get(Child, child_id)
    if child is None or child.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有找到这个孩子的档案")
    return child


def own_record(db: Session, model: type[T], record_id: int, user: User) -> tuple[T, Child]:
    """挂在孩子上的任意记录（练习、错题、提问、提问卡），校验归属后返回记录和孩子。"""
    row = db.get(model, record_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有找到这条记录")
    child = db.get(Child, row.child_id)  # type: ignore[attr-defined]
    if child is None or child.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有找到这条记录")
    return row, child


def model_config(request: Request, db: Session, user: User) -> ModelConfig:
    row = db.get(ModelSetting, user.id)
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
    return Harness(
        chat_model(request, db, user),
        request.app.state.sessions,
        user_id=user.id,
        child_id=child.id if child is not None else None,
    )

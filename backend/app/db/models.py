"""数据表。

家长或机构持有孩子档案，所有学习数据挂在档案上。
孩子账号通过 ChildLogin 绑定到一个档案。
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------- 账号 ----------


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    account: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    display_name: Mapped[str] = mapped_column(String(40), default="")
    role: Mapped[str] = mapped_column(String(16), default="parent")
    can_issue: Mapped[bool] = mapped_column(Boolean, default=False)
    profile: Mapped[Child | None] = relationship(secondary="child_logins", viewonly=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LoginSession(Base):
    __tablename__ = "login_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_digest: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ModelSetting(Base):
    """每个账号自己的大模型接入配置。密钥加密后存储，接口不回传明文。"""

    __tablename__ = "model_settings"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    base_url: Mapped[str] = mapped_column(String(300), default="")
    model: Mapped[str] = mapped_column(String(100), default="")
    api_key_enc: Mapped[str] = mapped_column(Text, default="")
    vision: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Child(Base):
    __tablename__ = "children"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(40))
    grade: Mapped[int] = mapped_column(Integer)  # 1–6 小学，7–9 初中，10–12 高中
    login: Mapped[ChildLogin | None] = relationship(viewonly=True, lazy="selectin")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ChildLogin(Base):
    __tablename__ = "child_logins"

    child_id: Mapped[int] = mapped_column(ForeignKey("children.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)


# ---------- 学习数据（都挂在孩子上） ----------


def _child_fk() -> Mapped[int]:
    return mapped_column(ForeignKey("children.id", ondelete="CASCADE"), index=True)


class Mastery(Base):
    """孩子对一个知识点的掌握情况，全部由代码计算。"""

    __tablename__ = "masteries"
    __table_args__ = (UniqueConstraint("child_id", "kp_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    child_id: Mapped[int] = _child_fk()
    kp_id: Mapped[str] = mapped_column(String(40))
    subject: Mapped[str] = mapped_column(String(20))
    level: Mapped[float] = mapped_column(Float, default=0.0)  # 0–1
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    correct: Mapped[int] = mapped_column(Integer, default=0)
    last_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 难度档（1–5）：独立做对升档、靠提示做对留档、卡住了退档，出题默认用这一档。
    tier: Mapped[int] = mapped_column(Integer, default=2)
    tier_reason: Mapped[str] = mapped_column(Text, default="")  # 最近一次升降档的理由


class Exercise(Base):
    """一道练习题。只有命题与复核答案一致的题才会入库。"""

    __tablename__ = "exercises"

    id: Mapped[int] = mapped_column(primary_key=True)
    child_id: Mapped[int] = _child_fk()
    subject: Mapped[str] = mapped_column(String(20))
    kp_id: Mapped[str] = mapped_column(String(40))
    difficulty: Mapped[int] = mapped_column(Integer, default=2)
    stem: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    steps: Mapped[list] = mapped_column(JSON, default=list)
    key_idea: Mapped[str] = mapped_column(Text, default="")
    check_note: Mapped[str] = mapped_column(Text, default="")
    review_of: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 错题复习时指向错题
    hints_used: Mapped[int] = mapped_column(Integer, default=0)
    last_hint: Mapped[str] = mapped_column(Text, default="")
    revealed: Mapped[bool] = mapped_column(Boolean, default=False)
    finished: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Attempt(Base):
    __tablename__ = "attempts"

    id: Mapped[int] = mapped_column(primary_key=True)
    exercise_id: Mapped[int] = mapped_column(
        ForeignKey("exercises.id", ondelete="CASCADE"), index=True
    )
    child_id: Mapped[int] = _child_fk()
    answer: Mapped[str] = mapped_column(Text)
    verdict: Mapped[str] = mapped_column(String(10))  # correct / partial / wrong
    feedback: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Mistake(Base):
    """错题：按间隔复习，复习时出同知识点的新题。"""

    __tablename__ = "mistakes"

    id: Mapped[int] = mapped_column(primary_key=True)
    child_id: Mapped[int] = _child_fk()
    subject: Mapped[str] = mapped_column(String(20))
    kp_ids: Mapped[list] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(20))  # exercise / ask
    source_id: Mapped[int] = mapped_column(Integer)
    stem: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text, default="")
    steps: Mapped[list] = mapped_column(JSON, default=list)
    note: Mapped[str] = mapped_column(Text, default="")
    stage: Mapped[int] = mapped_column(Integer, default=0)
    next_review: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(10), default="active")  # active / mastered / archived
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AskThread(Base):
    """孩子带来的一道题（拍照或打字），由两次独立求解交叉核验参考答案。"""

    __tablename__ = "ask_threads"

    id: Mapped[int] = mapped_column(primary_key=True)
    child_id: Mapped[int] = _child_fk()
    subject: Mapped[str] = mapped_column(String(20))
    image_path: Mapped[str] = mapped_column(String(300), default="")
    stem: Mapped[str] = mapped_column(Text, default="")
    kp_ids: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="confirm")  # confirm / ready / failed
    # verified 两次独立求解一致；arbitrated 不一致、经第三次求解裁决；unverified 未能求解
    check_state: Mapped[str] = mapped_column(String(20), default="")
    check_note: Mapped[str] = mapped_column(Text, default="")
    answer: Mapped[str] = mapped_column(Text, default="")
    steps: Mapped[list] = mapped_column(JSON, default=list)
    key_idea: Mapped[str] = mapped_column(Text, default="")
    revealed: Mapped[bool] = mapped_column(Boolean, default=False)
    solved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AskMessage(Base):
    __tablename__ = "ask_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[int] = mapped_column(
        ForeignKey("ask_threads.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(10))  # child / tutor / system
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ParentCard(Base):
    """家长提问卡：给家长的通俗说明 + 可以问孩子的小问题 + 判断要点。"""

    __tablename__ = "parent_cards"

    id: Mapped[int] = mapped_column(primary_key=True)
    child_id: Mapped[int] = _child_fk()
    subject: Mapped[str] = mapped_column(String(20))
    kp_id: Mapped[str] = mapped_column(String(40), default="")
    mistake_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    explain: Mapped[str] = mapped_column(Text, default="")
    questions: Mapped[list] = mapped_column(JSON, default=list)
    result: Mapped[str] = mapped_column(String(10), default="")  # yes / partial / no
    child_said: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ---------- 决策日志 ----------


class DecisionLog(Base):
    """每次模型调用一行：模型原本说了什么、把关后最终用了什么、改了哪里。

    status：accepted 原样采用；rewritten 越线被把关改写；rejected 不放行；
    fallback 模型没给出可用结果，用了兜底；failed 失败且没有兜底。
    """

    __tablename__ = "decision_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    child_id: Mapped[int | None] = mapped_column(
        ForeignKey("children.id", ondelete="CASCADE"), nullable=True, index=True
    )
    role: Mapped[str] = mapped_column(String(20))
    task: Mapped[str] = mapped_column(String(20))
    ref: Mapped[str] = mapped_column(String(60), default="")  # 关联的记录，例如 exercise:12、ask:3、kp:编号
    status: Mapped[str] = mapped_column(String(12))
    proposal: Mapped[str] = mapped_column(Text, default="")  # 模型原始输出（截断）
    final: Mapped[str] = mapped_column(Text, default="")  # 最终采用的结果（截断）
    changes: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

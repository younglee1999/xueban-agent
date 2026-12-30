"""所有模型调用的唯一入口：格式校验、出错退避重试、把关、兜底、记决策日志。

业务流程不直接调模型，而是 `await harness.call(角色, 材料, guard=..., fallback=...)`。这里保证：
- 模型回的 JSON 先按角色的输出格式校验，格式不对算失败；
- 可以重试的错误（超时、连不上、限流、服务端 5xx）退避后重试，最多两次；
- 有把关函数的，模型的提议要先过把关：越线的改写，不能放行的拒绝（Rejected）；
- 实在拿不到结果时，用事先写好的兜底顶上，不让流程断掉；
- 每次调用在决策日志里记一行：模型原本说了什么，最终用了什么，改了哪里。家长能在“家长中心”看到。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.agents.roles import RoleSpec
from app.agents.schemas import GradingResult, Hint, TutorTurn
from app.harness.guards import MAX_REPLY
from app.db.models import DecisionLog
from app.harness.errors import Rejected
from app.llm.base import ChatModel, ask_json
from app.llm.types import LLMError
from app.quota import ReplyMeter

T = TypeVar("T", bound=BaseModel)

ACCEPTED = "accepted"
REWRITTEN = "rewritten"
REJECTED = "rejected"
FALLBACK = "fallback"
FAILED = "failed"

STATUS_WORDS = {
    ACCEPTED: "原样采用",
    REWRITTEN: "越线，已改写",
    REJECTED: "不合格，已拦下",
    FALLBACK: "模型没给出可用结果，用了兜底",
    FAILED: "调用失败",
}

# 重试前等待的秒数：给接口一点恢复时间，又不让孩子等太久。
BACKOFF_SECONDS = (0.5, 1.5)
# 日志里每段文字最多留多少字。
KEEP_CHARS = 4000

Guard = Callable[[T], tuple[T, list[str]]]
Sleep = Callable[[float], Awaitable[None]]

_NO_FALLBACK: Any = object()


def _dump(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, BaseModel):
        text = value.model_dump_json()
    else:
        text = json.dumps(value, ensure_ascii=False, default=str)
    return text[:KEEP_CHARS]


class Harness:
    """绑定了“哪个账号、哪个孩子、用哪个模型”的调用入口。"""

    def __init__(
        self,
        model: ChatModel,
        sessions: sessionmaker | None,
        *,
        user_id: int,
        child_id: int | None = None,
        sleep: Sleep = asyncio.sleep,
        meter: ReplyMeter | None = None,
        read_session: Session | None = None,
        verify_profile: Callable[[Session], None] | None = None,
    ) -> None:
        self.model = model
        self.sessions = sessions
        self.user_id = user_id
        self.child_id = child_id
        self._sleep = sleep
        self.meter = meter
        self.accepted = False
        self._read_session = read_session
        self._verify_profile = verify_profile
        self._reserve_lock = asyncio.Lock()

    async def reserve(self) -> None:
        if self.meter is None:
            return
        async with self._reserve_lock:
            if self.meter.hold:
                return
            # 释放请求的只读连接，模型等待期间不占用连接池。
            db = self._read_session
            if db is not None and db.in_transaction():
                if db.new or db.dirty or db.deleted:
                    raise RuntimeError("请在修改学习记录之前预占次数")
                db.commit()
            await asyncio.to_thread(self.meter.begin)

    def commit(self, db: Session, *, billable: bool = True) -> None:
        if self._verify_profile:
            self._verify_profile(db)
        if self.meter:
            self.meter.commit(db, billable and self.accepted)
        else:
            db.commit()

    @property
    def is_mock(self) -> bool:
        return bool(self.model.is_mock)

    @property
    def vision(self) -> bool:
        return bool(self.model.vision)

    async def call(
        self,
        spec: RoleSpec[T],
        text: str,
        *,
        images: list[str] | None = None,
        context: dict | None = None,
        guard: Guard | None = None,
        fallback: T | Callable[[], T] = _NO_FALLBACK,
        ref: str = "",
    ) -> T:
        await self.reserve()
        started = time.perf_counter()
        raw: dict | None = None
        try:
            raw = await self._ask(spec, text, images, context)
            proposal = spec.schema.model_validate(raw)
        except (LLMError, ValidationError) as error:
            message = str(error) if isinstance(error, LLMError) else "模型返回的内容不符合格式"
            if fallback is not _NO_FALLBACK:
                value = fallback() if callable(fallback) else fallback
                self._log(spec, FALLBACK, raw, value, [], message, started, ref)
                return value
            self._log(spec, FAILED, raw, None, [], message, started, ref)
            if isinstance(error, LLMError):
                raise
            raise LLMError(message) from error

        if guard is None:
            self._log(spec, ACCEPTED, raw, proposal, [], "", started, ref)
            self.accepted = True
            return proposal
        try:
            final, changes = guard(proposal)
        except Rejected as rejected:
            self._log(spec, REJECTED, raw, None, [rejected.reason], "", started, ref)
            raise
        self._log(spec, REWRITTEN if changes else ACCEPTED, raw, final, changes, "", started, ref)
        # 空回复或直接泄露答案时，界面会改用固定文案。
        if isinstance(proposal, Hint):
            self.accepted = bool(proposal.hint.strip()) and proposal.hint == final.hint
        elif isinstance(proposal, TutorTurn):
            self.accepted = bool(proposal.reply.strip()) and final.reply.startswith(proposal.reply[:MAX_REPLY])
        elif isinstance(proposal, GradingResult):
            self.accepted = bool(proposal.feedback.strip()) and proposal.feedback == final.feedback
        else:
            self.accepted = True
        return final

    async def _ask(self, spec: RoleSpec, text: str, images: list[str] | None, context: dict | None) -> dict:
        for attempt in range(len(BACKOFF_SECONDS) + 1):
            try:
                return await ask_json(
                    self.model,
                    spec.task,
                    spec.system,
                    text,
                    temperature=spec.temperature,
                    context=context,
                    images=images,
                )
            except LLMError as error:
                if not error.retryable or attempt == len(BACKOFF_SECONDS):
                    raise
                await self._sleep(BACKOFF_SECONDS[attempt])
        raise LLMError("模型调用失败")  # 走不到这里，留给类型检查

    def _log(
        self,
        spec: RoleSpec,
        status: str,
        raw: dict | None,
        final: Any,
        changes: list[str],
        error: str,
        started: float,
        ref: str,
    ) -> None:
        """用单独的数据库会话写日志：调用失败、业务回滚时，这一行也留得下来。写不进去不影响主流程。"""
        if self.sessions is None:
            return
        try:
            with self.sessions() as db:
                if self._verify_profile:
                    self._verify_profile(db)
                db.add(
                    DecisionLog(
                        user_id=self.user_id,
                        child_id=self.child_id,
                        role=spec.role,
                        task=spec.task,
                        ref=ref[:60],
                        status=status,
                        proposal=_dump(raw),
                        final=_dump(final),
                        changes=list(changes),
                        error=error[:KEEP_CHARS],
                        duration_ms=int((time.perf_counter() - started) * 1000),
                    )
                )
                db.commit()
        except SQLAlchemyError:
            pass

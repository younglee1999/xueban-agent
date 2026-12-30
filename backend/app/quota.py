"""项目二按登录账号记账。时间存 UTC，订阅和额度按北京时间计算。"""

import calendar
import hashlib
import threading
import uuid
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException, Request
from sqlalchemy import ForeignKey, String, UniqueConstraint, delete, func, or_, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.db.base import Base
from app.db.models import User, utcnow

BEIJING = timezone(timedelta(hours=8))
INITIAL_BALANCE = 10
HOLD_TIME = timedelta(minutes=15)


class Invite(Base):
    __tablename__ = "quota_invites"

    id: Mapped[int] = mapped_column(primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), unique=True)
    issuer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))
    amount: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    revoked: Mapped[bool] = mapped_column(default=False)
    redeemed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    redeemed_at: Mapped[datetime | None]
    starts_at: Mapped[datetime | None]
    ends_at: Mapped[datetime | None]


class ReplyUse(Base):
    __tablename__ = "quota_replies"
    __table_args__ = (UniqueConstraint("user_id", "request_key"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    request_key: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(7))
    day: Mapped[date]
    pending_until: Mapped[datetime | None]


def local_time(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc).astimezone(BEIJING)


def end_date(start: datetime, kind: str) -> datetime:
    if kind == "week":
        return start + timedelta(days=7)
    local = local_time(start)
    year, month = divmod(local.month - 1 + {"month": 1, "quarter": 3, "year": 12}[kind], 12)
    year += local.year
    month += 1
    day = min(local.day, calendar.monthrange(year, month)[1])
    end = local.replace(year=year, month=month, day=day)
    return end.astimezone(timezone.utc).replace(tzinfo=None)


def lock_account(db: Session, user_id: int, *, issuer: bool = False) -> None:
    # SQLite 也需要在读取余额前取得写锁。只在短事务中持有。
    stmt = update(User).where(User.id == user_id)
    if issuer:
        stmt = stmt.where(User.role == "institution", User.can_issue.is_(True))
    if db.execute(stmt.values(id=User.id)).rowcount != 1:
        raise HTTPException(403, "账号权限已变更，请重新登录")


def summary(db: Session, user_id: int, now: datetime) -> dict:
    local = local_time(now)
    plans = [
        dict(kind=row.kind, daily_limit=row.amount,
             starts_at=local_time(row.starts_at), ends_at=local_time(row.ends_at))
        for row in db.scalars(select(Invite).where(
            Invite.redeemed_by == user_id, Invite.ends_at > now
        ).order_by(Invite.starts_at))
    ]
    active = plans[0] if plans and plans[0]["starts_at"] <= local else None
    limit = active["daily_limit"] if active else 0
    extra = db.scalar(select(func.sum(Invite.amount)).where(
        Invite.redeemed_by == user_id, Invite.kind == "count"
    )) or 0
    used = dict(db.execute(select(ReplyUse.source, func.count()).where(
        ReplyUse.user_id == user_id,
        or_(ReplyUse.pending_until.is_(None), ReplyUse.pending_until > now),
        or_(ReplyUse.source == "balance", ReplyUse.day == local.date()),
    ).group_by(ReplyUse.source)).all())
    balance = INITIAL_BALANCE + extra - used.get("balance", 0)
    remaining = max(0, limit - used.get("daily", 0))
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return dict(balance=balance, daily_limit=limit, daily_remaining=remaining,
                subscription=active, subscriptions=plans,
                next_reset_at=midnight if plans and plans[-1]["ends_at"] > midnight else None,
                next_source="daily" if remaining else "balance" if balance > 0 else None)


class ReplyMeter:
    """一次交互中的重试及多角色调用共用一次预占，和最终业务结果一起结算。"""

    def __init__(self, request: Request, user_id: int):
        self.sessions = request.app.state.sessions
        self.user_id = user_id
        key = request.headers.get("Idempotency-Key") or uuid.uuid4().hex
        self.key = hashlib.sha256(key.encode()).hexdigest()
        self.hold: str | None = None
        self.daily_limit = 0
        self._lock = threading.Lock()
        self._closed = False

    def begin(self) -> None:
        # 请求被取消后，已排队的工作线程可能比清理代码更晚启动。
        with self._lock:
            if not self._closed and not self.hold:
                self._reserve()

    def _reserve(self) -> None:
        with self.sessions.begin() as db:
            lock_account(db, self.user_id)
            now = utcnow()
            db.execute(delete(ReplyUse).where(
                ReplyUse.user_id == self.user_id, ReplyUse.pending_until <= now
            ))
            previous = db.scalar(select(ReplyUse).where(
                ReplyUse.user_id == self.user_id, ReplyUse.request_key == self.key
            ))
            if previous is not None:
                if previous.pending_until is not None:
                    raise HTTPException(409, "上一条请求正在处理，请稍后重试", headers={"Retry-After": "2"})
                raise HTTPException(409, "请求已完成，请刷新或查看学习记录")
            account = summary(db, self.user_id, now)
            self.daily_limit = account["daily_limit"]
            source = account["next_source"]
            if not source:
                raise HTTPException(402, "可用次数已用完，请向线下老师领取邀请码")
            self.hold = uuid.uuid4().hex
            db.add(ReplyUse(id=self.hold, user_id=self.user_id, request_key=self.key,
                            source=source, day=local_time(now).date(), pending_until=now + HOLD_TIME))

    def _settle(self, db: Session) -> None:
        lock_account(db, self.user_id)
        now = utcnow()
        row = db.scalar(select(ReplyUse).where(
            ReplyUse.id == self.hold, ReplyUse.pending_until > now
        ))
        if row is None:
            raise HTTPException(409, "本次请求已超时，请重试")
        if row.source == "balance" and self.daily_limit:
            # 已成功的回复优先享用预占日的额度，避免其他在途请求失败后多扣余额。
            same_day = (ReplyUse.user_id == self.user_id, ReplyUse.day == row.day,
                        ReplyUse.source == "daily")
            spent = db.scalar(select(func.count()).where(*same_day, ReplyUse.pending_until.is_(None)))
            if spent < self.daily_limit:
                pending = db.scalars(select(ReplyUse).where(*same_day, ReplyUse.pending_until > now)).all()
                if spent + len(pending) >= self.daily_limit:
                    pending[0].source = "balance"
                row.source = "daily"
        row.pending_until = None

    def commit(self, db: Session, billable: bool) -> None:
        if self.hold:
            if billable:
                self._settle(db)
            else:
                db.execute(delete(ReplyUse).where(ReplyUse.id == self.hold))
        db.commit()
        self.hold = None

    def release(self) -> None:
        with self._lock:
            self._closed = True
            if self.hold:
                with self.sessions.begin() as db:
                    db.execute(delete(ReplyUse).where(
                        ReplyUse.id == self.hold, ReplyUse.pending_until.is_not(None)
                    ))
                self.hold = None

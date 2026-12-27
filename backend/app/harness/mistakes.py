"""错题本与间隔复习：每通过一次，间隔翻倍；没通过就从头再来。"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Mistake

INTERVALS = [1, 2, 4, 8, 16]  # 第 n 次通过后，隔几天再复习


def add_mistake(
    db: Session,
    *,
    child_id: int,
    subject: str,
    kp_ids: list[str],
    source: str,
    source_id: int,
    stem: str,
    answer: str = "",
    steps: list | None = None,
    note: str = "",
) -> Mistake:
    """同一道题只记一次错题。"""
    existing = db.scalar(
        select(Mistake).where(
            Mistake.child_id == child_id, Mistake.source == source, Mistake.source_id == source_id
        )
    )
    if existing is not None:
        if note and note not in existing.note:
            existing.note = f"{existing.note}；{note}".strip("；")
        return existing
    mistake = Mistake(
        child_id=child_id,
        subject=subject,
        kp_ids=list(kp_ids),
        source=source,
        source_id=source_id,
        stem=stem,
        answer=answer,
        steps=list(steps or []),
        note=note,
        stage=0,
        next_review=date.today() + timedelta(days=INTERVALS[0]),
        status="active",
    )
    db.add(mistake)
    return mistake


def due(db: Session, child_id: int, today: date | None = None) -> list[Mistake]:
    today = today or date.today()
    return list(
        db.scalars(
            select(Mistake)
            .where(
                Mistake.child_id == child_id,
                Mistake.status == "active",
                Mistake.next_review <= today,
            )
            .order_by(Mistake.next_review, Mistake.id)
        )
    )


def settle(mistake: Mistake, passed: bool, today: date | None = None) -> None:
    today = today or date.today()
    if passed:
        mistake.stage += 1
        if mistake.stage >= len(INTERVALS):
            mistake.status = "mastered"
            return
        mistake.next_review = today + timedelta(days=INTERVALS[mistake.stage])
    else:
        mistake.stage = 0
        mistake.next_review = today + timedelta(days=INTERVALS[0])

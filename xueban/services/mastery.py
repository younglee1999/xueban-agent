"""掌握度：每次作答按结果更新，全部由代码计算，不让模型给分。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Mastery, utcnow

STABLE = 0.75
SHAKY = 0.4
VERDICT_SCORE = {"correct": 1.0, "partial": 0.5, "wrong": 0.0}


def label(level: float, attempts: int) -> str:
    if attempts == 0:
        return "未练"
    if level >= STABLE:
        return "稳"
    if level >= SHAKY:
        return "不稳"
    return "不会"


def score_for(verdict: str, hints_used: int) -> float:
    """答对但用了提示，得分打折；最多用三级提示，仍按 0.4 计。"""
    base = VERDICT_SCORE.get(verdict, 0.0)
    return base * max(0.4, 1 - 0.2 * hints_used)


def record(
    db: Session,
    *,
    child_id: int,
    kp_id: str,
    subject: str,
    score: float,
    weight: float = 1.0,
    counted: bool = True,
) -> Mastery:
    """把一次表现计入掌握度。weight 小于 1 表示证据较弱（例如家长口头提问）。"""
    row = db.scalar(select(Mastery).where(Mastery.child_id == child_id, Mastery.kp_id == kp_id))
    if row is None:
        row = Mastery(child_id=child_id, kp_id=kp_id, subject=subject, level=0.0, attempts=0, correct=0)
        db.add(row)
    # 第一次有证据时变化快一些，之后逐步收敛。
    rate = (0.6 if not row.attempts else 0.35) * weight
    row.level = round(min(1.0, max(0.0, row.level + rate * (score - row.level))), 4)
    if counted:
        row.attempts += 1
        row.correct += 1 if score >= 0.99 else 0
    elif not row.attempts:
        row.attempts = 1
    row.last_at = utcnow()
    return row

"""学生模型：每个孩子、每个知识点的掌握度和难度档，全部由代码按作答记录计算，模型给的数字一律不用。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Mastery, utcnow

STABLE = 0.75
SHAKY = 0.4
VERDICT_SCORE = {"correct": 1.0, "partial": 0.5, "wrong": 0.0}

MIN_TIER = 1
MAX_TIER = 5
START_TIER = 2

# 一道题结束时的情况，决定难度档怎么动。
INDEPENDENT = "independent"  # 第一次作答就对，没用提示
HELPED = "helped"  # 做对了，但用了提示或试了几次
STUCK = "stuck"  # 没做出来，看了解答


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


def _row(db: Session, child_id: int, kp_id: str, subject: str) -> Mastery:
    row = db.scalar(select(Mastery).where(Mastery.child_id == child_id, Mastery.kp_id == kp_id))
    if row is None:
        row = Mastery(
            child_id=child_id, kp_id=kp_id, subject=subject, level=0.0, attempts=0, correct=0,
            tier=START_TIER, tier_reason="",
        )
        db.add(row)
    return row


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
    row = _row(db, child_id, kp_id, subject)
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


def tier_of(db: Session, child_id: int, kp_id: str) -> int:
    row = db.scalar(select(Mastery).where(Mastery.child_id == child_id, Mastery.kp_id == kp_id))
    return row.tier if row is not None and row.tier else START_TIER


def move_tier(
    db: Session, *, child_id: int, kp_id: str, subject: str, difficulty: int, outcome: str
) -> str:
    """一道题结束后调整这个知识点的难度档，返回变化说明（没变返回空字符串）。

    - 在当前档或更难的题上独立做对：升到这道题的下一档；
    - 靠提示或多次尝试做对：留在本档；
    - 在当前档或更容易的题上卡住（看了解答）：退到这道题的下一档以下；
      挑战更难的题没做出来不退档。
    每次最多影响到相邻一档，理由记在 tier_reason 里。
    """
    row = _row(db, child_id, kp_id, subject)
    current = row.tier or START_TIER
    target = current
    if outcome == INDEPENDENT and difficulty >= current:
        target = min(MAX_TIER, difficulty + 1)
        reason = f"第 {difficulty} 档的题独立做对"
    elif outcome == STUCK and difficulty <= current:
        target = max(MIN_TIER, difficulty - 1)
        reason = f"第 {difficulty} 档的题没做出来，看了解答"
    if target == current:
        return ""
    row.tier = target
    row.tier_reason = f"{reason}：第 {current} 档 → 第 {target} 档"
    return row.tier_reason

"""今日建议、知识地图、学习报告：都由代码从记录里统计，不调用模型。"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.kb import Curriculum, grade_name
from app.db.models import Attempt, Child, Mastery, Mistake, ParentCard, utcnow
from app.harness import mistakes as review
from app.harness import student_model as mastery


def _masteries(db: Session, child: Child) -> dict[str, Mastery]:
    return {row.kp_id: row for row in db.scalars(select(Mastery).where(Mastery.child_id == child.id))}


def map_view(db: Session, curriculum: Curriculum, child: Child, subject: str, grade: int) -> list[dict]:
    known = _masteries(db, child)
    units = []
    for unit, points in curriculum.units(subject, grade):
        rows = []
        for point in points:
            row = known.get(point.id)
            level, attempts = (row.level, row.attempts) if row else (0.0, 0)
            rows.append(
                {
                    "id": point.id,
                    "name": point.name,
                    "level": round(level, 2),
                    "attempts": attempts,
                    "label": mastery.label(level, attempts),
                    "tier": (row.tier if row and row.tier else mastery.START_TIER),
                    "tier_reason": row.tier_reason if row else "",
                }
            )
        units.append({"unit": unit, "points": rows})
    return units


def _point_view(curriculum: Curriculum, row: Mastery) -> dict:
    point = curriculum.point(row.kp_id)
    return {
        "id": row.kp_id,
        "name": point.name if point else row.kp_id,
        "subject": row.subject,
        "grade": grade_name(point.grade) if point else "",
        "level": round(row.level, 2),
        "label": mastery.label(row.level, row.attempts),
    }


def today(db: Session, curriculum: Curriculum, child: Child) -> dict:
    known = _masteries(db, child)
    weak = sorted(
        (row for row in known.values() if row.attempts and row.level < mastery.STABLE),
        key=lambda row: row.level,
    )[:6]
    fresh = []
    for subject in curriculum.subjects_for(child.grade):
        for point in curriculum.points_of(subject.id, child.grade):
            if point.id not in known:
                fresh.append({"id": point.id, "name": point.name, "subject": subject.id, "subject_name": subject.name, "unit": point.unit})
                break
    pending_cards = db.scalar(
        select(func.count()).where(ParentCard.child_id == child.id, ParentCard.result == "")
    )
    return {
        "due": [
            {"id": m.id, "stem": m.stem[:80], "subject": m.subject, "stage": m.stage}
            for m in review.due(db, child.id)
        ],
        "weak": [_point_view(curriculum, row) for row in weak],
        "fresh": fresh,
        "pending_cards": pending_cards or 0,
    }


def summary(db: Session, curriculum: Curriculum, child: Child) -> dict:
    known = _masteries(db, child)
    subjects = []
    for subject in curriculum.subjects_for(child.grade) or curriculum.subjects.values():
        rows = [row for row in known.values() if row.subject == subject.id and row.attempts]
        groups: dict[str, list[dict]] = {"稳": [], "不稳": [], "不会": []}
        for row in sorted(rows, key=lambda r: r.level):
            groups[mastery.label(row.level, row.attempts)].append(_point_view(curriculum, row))
        subjects.append(
            {
                "id": subject.id,
                "name": subject.name,
                "practiced": len(rows),
                "total": len(curriculum.points_upto(subject.id, child.grade)),
                "average": round(sum(r.level for r in rows) / len(rows), 2) if rows else None,
                "groups": groups,
            }
        )
    since = utcnow() - timedelta(days=7)
    attempts = list(
        db.scalars(select(Attempt).where(Attempt.child_id == child.id, Attempt.created_at >= since))
    )
    mistakes = list(db.scalars(select(Mistake).where(Mistake.child_id == child.id)))
    cards = list(db.scalars(select(ParentCard).where(ParentCard.child_id == child.id)))
    answered = [card for card in cards if card.result]
    return {
        "child": {"id": child.id, "name": child.name, "grade": child.grade, "grade_name": grade_name(child.grade)},
        "subjects": subjects,
        "week": {
            "attempts": len(attempts),
            "correct": sum(1 for a in attempts if a.verdict == "correct"),
        },
        "mistakes": {
            "active": sum(1 for m in mistakes if m.status == "active"),
            "due": len(review.due(db, child.id)),
            "mastered": sum(1 for m in mistakes if m.status == "mastered"),
        },
        "parent_cards": {
            "total": len(cards),
            "answered": len(answered),
            "yes": sum(1 for c in answered if c.result == "yes"),
            "partial": sum(1 for c in answered if c.result == "partial"),
            "no": sum(1 for c in answered if c.result == "no"),
        },
    }

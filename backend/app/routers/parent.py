"""家长中心：家长提问卡、模型输出把关记录。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import DecisionLog, ParentCard, User
from app.deps import manager_user, get_db, harness, own_child, own_record
from app.harness import parent
from app.harness.invoke import ACCEPTED, STATUS_WORDS
from app.kb import Curriculum

DECISION_LIMIT = 50
PREVIEW_CHARS = 600

router = APIRouter(prefix="/api", tags=["parent"])


class NewCard(BaseModel):
    subject: str | None = Field(default=None, max_length=20)


class ResultIn(BaseModel):
    result: str = Field(pattern="^(yes|partial|no)$")
    child_said: str = Field(default="", max_length=500)


def card_view(curriculum: Curriculum, card: ParentCard) -> dict:
    point = curriculum.point(card.kp_id) if card.kp_id else None
    subject = curriculum.subjects.get(card.subject)
    return {
        "id": card.id,
        "subject": card.subject,
        "subject_name": subject.name if subject else card.subject,
        "kp_name": point.name if point else "",
        "explain": card.explain,
        "questions": card.questions,
        "result": card.result,
        "child_said": card.child_said,
        "created_at": card.created_at.isoformat(),
    }


@router.get("/children/{child_id}/parent-cards")
def list_cards(child_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(manager_user)):
    child = own_child(db, child_id, user)
    rows = db.scalars(
        select(ParentCard).where(ParentCard.child_id == child.id).order_by(ParentCard.id.desc()).limit(30)
    )
    return [card_view(request.app.state.curriculum, row) for row in rows]


@router.post("/children/{child_id}/parent-cards")
async def new_card(
    child_id: int, body: NewCard, request: Request, db: Session = Depends(get_db), user: User = Depends(manager_user)
):
    child = own_child(db, child_id, user)
    curriculum = request.app.state.curriculum
    if body.subject and body.subject not in curriculum.subjects:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有这个学科")
    card = await parent.generate(db, harness(request, db, user, child), curriculum, child, body.subject)
    return card_view(curriculum, card)


@router.post("/parent-cards/{card_id}/result")
def card_result(
    card_id: int, body: ResultIn, request: Request, db: Session = Depends(get_db), user: User = Depends(manager_user)
):
    card, child = own_record(db, ParentCard, card_id, user)
    parent.record_result(db, child, card, body.result, body.child_said)
    return card_view(request.app.state.curriculum, card)


def decision_view(row: DecisionLog) -> dict:
    return {
        "id": row.id,
        "role": row.role,
        "task": row.task,
        "ref": row.ref,
        "status": row.status,
        "status_words": STATUS_WORDS.get(row.status, row.status),
        "changes": row.changes or [],
        "error": row.error,
        "proposal": row.proposal[:PREVIEW_CHARS],
        "final": row.final[:PREVIEW_CHARS],
        "duration_ms": row.duration_ms,
        "created_at": row.created_at.isoformat(),
    }


@router.get("/children/{child_id}/decisions")
def list_decisions(
    child_id: int,
    scope: str = Query(default="flagged", pattern="^(flagged|all)$"),
    db: Session = Depends(get_db),
    user: User = Depends(manager_user),
):
    """模型调用的决策日志。默认只列被改写、拦下、兜底、失败的，家长据此了解模型哪里不可靠。"""
    child = own_child(db, child_id, user)
    authors = [user.id]
    if child.login:
        authors.append(child.login.user_id)
    query = select(DecisionLog).where(DecisionLog.child_id == child.id, DecisionLog.user_id.in_(authors))
    if scope == "flagged":
        query = query.where(DecisionLog.status != ACCEPTED)
    rows = db.scalars(query.order_by(DecisionLog.id.desc()).limit(DECISION_LIMIT))
    return [decision_view(row) for row in rows]

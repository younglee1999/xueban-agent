"""家长提问卡。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..curriculum import Curriculum
from ..deps import chat_model, current_user, get_db, own_child, own_record
from ..models import ParentCard, User
from ..services import parent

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
def list_cards(child_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    child = own_child(db, child_id, user)
    rows = db.scalars(
        select(ParentCard).where(ParentCard.child_id == child.id).order_by(ParentCard.id.desc()).limit(30)
    )
    return [card_view(request.app.state.curriculum, row) for row in rows]


@router.post("/children/{child_id}/parent-cards")
async def new_card(
    child_id: int, body: NewCard, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    child = own_child(db, child_id, user)
    curriculum = request.app.state.curriculum
    if body.subject and body.subject not in curriculum.subjects:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有这个学科")
    card = await parent.generate(db, chat_model(request, db, user), curriculum, child, body.subject)
    return card_view(curriculum, card)


@router.post("/parent-cards/{card_id}/result")
def card_result(
    card_id: int, body: ResultIn, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    card, child = own_record(db, ParentCard, card_id, user)
    parent.record_result(db, child, card, body.result, body.child_said)
    return card_view(request.app.state.curriculum, card)

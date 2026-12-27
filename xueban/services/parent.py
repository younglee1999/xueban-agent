"""家长提问卡：从孩子最近的错题或薄弱知识点出发，生成家长能问孩子的小问题。"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import prompts
from ..curriculum import Curriculum, grade_name
from ..llm import ChatModel, ask_json
from ..models import Child, Mastery, Mistake, ParentCard, utcnow
from . import mastery
from .errors import ServiceError

RESULT_SCORE = {"yes": 1.0, "partial": 0.5, "no": 0.0}
RESULT_WEIGHT = 0.3  # 口头回答是较弱的证据，影响小于正式做题


def _pick_source(db: Session, child: Child, subject: str | None) -> tuple[Mistake | None, Mastery | None]:
    recent = {
        card.mistake_id
        for card in db.scalars(
            select(ParentCard).where(
                ParentCard.child_id == child.id, ParentCard.created_at >= utcnow() - timedelta(days=7)
            )
        )
        if card.mistake_id
    }
    query = select(Mistake).where(Mistake.child_id == child.id, Mistake.status == "active")
    if subject:
        query = query.where(Mistake.subject == subject)
    for mistake in db.scalars(query.order_by(Mistake.created_at.desc())):
        if mistake.id not in recent:
            return mistake, None
    query = select(Mastery).where(Mastery.child_id == child.id, Mastery.attempts > 0)
    if subject:
        query = query.where(Mastery.subject == subject)
    weakest = db.scalar(query.order_by(Mastery.level).limit(1))
    return None, weakest


async def generate(
    db: Session, model: ChatModel, curriculum: Curriculum, child: Child, subject: str | None = None
) -> ParentCard:
    mistake, weak = _pick_source(db, child, subject)
    if mistake is None and weak is None:
        raise ServiceError("孩子还没有练习记录。先做几道题，再来生成提问卡。")
    kp_id = (mistake.kp_ids[0] if mistake and mistake.kp_ids else weak.kp_id if weak else "")
    point = curriculum.point(kp_id) if kp_id else None
    card_subject = mistake.subject if mistake else weak.subject  # type: ignore[union-attr]
    subject_name = curriculum.subjects[card_subject].name if card_subject in curriculum.subjects else card_subject
    request = f"年级：{grade_name(child.grade)}\n学科：{subject_name}\n"
    if point:
        request += f"知识点：{point.unit} / {point.name}\n"
    if mistake:
        request += f"孩子最近做错的题：{mistake.stem}\n正确答案：{mistake.answer or '（无）'}\n出错情况：{mistake.note or '没做对'}\n"
    else:
        request += f"这是孩子目前掌握得最弱的知识点（掌握度 {weak.level:.0%}）。\n"  # type: ignore[union-attr]
    result = await ask_json(
        model,
        "parent_card",
        prompts.PARENT_CARD,
        request,
        temperature=0.6,
        context={"kp_name": point.name if point else "", "stem": mistake.stem if mistake else ""},
    )
    questions = []
    for item in result.get("questions", [])[:3]:
        if not isinstance(item, dict) or not str(item.get("q", "")).strip():
            continue
        expect = item.get("expect", [])
        questions.append(
            {
                "q": str(item["q"]).strip(),
                "expect": [str(x) for x in expect] if isinstance(expect, list) else [str(expect)],
                "if_stuck": str(item.get("if_stuck", "")).strip(),
            }
        )
    if not questions:
        raise ServiceError("没能生成提问卡，请稍后再试")
    card = ParentCard(
        child_id=child.id,
        subject=card_subject,
        kp_id=kp_id,
        mistake_id=mistake.id if mistake else None,
        explain=str(result.get("explain", "")).strip(),
        questions=questions,
    )
    db.add(card)
    db.commit()
    return card


def record_result(db: Session, child: Child, card: ParentCard, result: str, child_said: str) -> ParentCard:
    if result not in RESULT_SCORE:
        raise ServiceError("请选择孩子回答的情况")
    first_time = not card.result
    card.result = result
    card.child_said = child_said.strip()[:500]
    card.answered_at = utcnow()
    if first_time and card.kp_id:
        mastery.record(
            db,
            child_id=child.id,
            kp_id=card.kp_id,
            subject=card.subject,
            score=RESULT_SCORE[result],
            weight=RESULT_WEIGHT,
            counted=False,
        )
    db.commit()
    return card

"""练习与错题复习。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.kb import Curriculum, grade_name
from app.deps import current_user, get_db, harness, own_child, own_record
from app.db.models import Attempt, Exercise, Mistake, User
from app.harness import practice
from app.harness.errors import ServiceError

router = APIRouter(prefix="/api", tags=["learning"])


class NewExercise(BaseModel):
    kp_id: str = Field(min_length=1, max_length=40)
    difficulty: int | None = Field(default=None, ge=1, le=5)  # 不填就按这个知识点当前的难度档


class AnswerIn(BaseModel):
    answer: str = Field(min_length=1, max_length=4000)


class HintIn(BaseModel):
    level: int = Field(default=1, ge=1, le=3)


def exercise_view(db: Session, curriculum: Curriculum, exercise: Exercise) -> dict:
    point = curriculum.point(exercise.kp_id)
    attempts = db.scalars(select(Attempt).where(Attempt.exercise_id == exercise.id).order_by(Attempt.id))
    open_answer = exercise.finished or exercise.revealed
    return {
        "id": exercise.id,
        "child_id": exercise.child_id,
        "subject": exercise.subject,
        "kp_id": exercise.kp_id,
        "kp_name": point.name if point else exercise.kp_id,
        "unit": point.unit if point else "",
        "grade_name": grade_name(point.grade) if point else "",
        "difficulty": exercise.difficulty,
        "stem": exercise.stem,
        "check_note": exercise.check_note,
        "hints_used": exercise.hints_used,
        "last_hint": exercise.last_hint,
        "finished": exercise.finished,
        "revealed": exercise.revealed,
        "review_of": exercise.review_of,
        "attempts": [
            {"answer": a.answer, "verdict": a.verdict, "feedback": a.feedback} for a in attempts
        ],
        "answer": exercise.answer if open_answer else None,
        "steps": exercise.steps if open_answer else None,
        "key_idea": exercise.key_idea if open_answer else None,
    }


def mistake_view(curriculum: Curriculum, mistake: Mistake) -> dict:
    return {
        "id": mistake.id,
        "subject": mistake.subject,
        "kp_names": [p.name for p in (curriculum.point(k) for k in mistake.kp_ids) if p],
        "source": mistake.source,
        "stem": mistake.stem,
        "answer": mistake.answer,
        "steps": mistake.steps,
        "note": mistake.note,
        "stage": mistake.stage,
        "next_review": mistake.next_review.isoformat(),
        "status": mistake.status,
    }


@router.post("/children/{child_id}/exercises")
async def new_exercise(
    child_id: int,
    body: NewExercise,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    child = own_child(db, child_id, user)
    curriculum = request.app.state.curriculum
    point = curriculum.point(body.kp_id)
    if point is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有这个知识点")
    exercise = await practice.create_exercise(
        db, harness(request, db, user, child), curriculum, child, point, body.difficulty
    )
    return exercise_view(db, curriculum, exercise)


@router.get("/exercises/{exercise_id}")
def get_exercise(exercise_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    exercise, _ = own_record(db, Exercise, exercise_id, user)
    return exercise_view(db, request.app.state.curriculum, exercise)


@router.post("/exercises/{exercise_id}/answer")
async def answer_exercise(
    exercise_id: int,
    body: AnswerIn,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    exercise, child = own_record(db, Exercise, exercise_id, user)
    result = await practice.grade(db, harness(request, db, user, child), child, exercise, body.answer)
    return {"result": result, "exercise": exercise_view(db, request.app.state.curriculum, exercise)}


@router.post("/exercises/{exercise_id}/hint")
async def exercise_hint(
    exercise_id: int,
    body: HintIn,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    exercise, child = own_record(db, Exercise, exercise_id, user)
    text = await practice.hint(db, harness(request, db, user, child), exercise, body.level)
    return {"level": body.level, "hint": text}


@router.post("/exercises/{exercise_id}/reveal")
def reveal_exercise(exercise_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    exercise, child = own_record(db, Exercise, exercise_id, user)
    shown = practice.reveal(db, child, exercise)
    return {**exercise_view(db, request.app.state.curriculum, exercise), "tier_change": shown["tier_change"]}


@router.get("/children/{child_id}/mistakes")
def list_mistakes(
    child_id: int,
    request: Request,
    status_filter: str = Query(default="active", alias="status", pattern="^(active|mastered|archived)$"),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    child = own_child(db, child_id, user)
    rows = db.scalars(
        select(Mistake)
        .where(Mistake.child_id == child.id, Mistake.status == status_filter)
        .order_by(Mistake.next_review, Mistake.id)
    )
    return [mistake_view(request.app.state.curriculum, row) for row in rows]


@router.post("/mistakes/{mistake_id}/review")
async def review_mistake(
    mistake_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    mistake, child = own_record(db, Mistake, mistake_id, user)
    if mistake.status != "active":
        raise ServiceError("这道错题不在复习中")
    curriculum = request.app.state.curriculum
    point = next((p for p in (curriculum.point(k) for k in mistake.kp_ids) if p), None)
    if point is None:
        raise ServiceError("这道错题没有关联到知识点，无法自动出复习题。可以在“问老师”里再讲一遍原题。")
    exercise = await practice.create_exercise(
        db, harness(request, db, user, child), curriculum, child, point, None, review_of=mistake
    )
    return exercise_view(db, curriculum, exercise)


@router.post("/mistakes/{mistake_id}/{action}")
def change_mistake(
    mistake_id: int,
    action: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    if action not in ("archive", "restore"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "不支持的操作")
    mistake, _ = own_record(db, Mistake, mistake_id, user)
    mistake.status = "archived" if action == "archive" else "active"
    db.commit()
    return mistake_view(request.app.state.curriculum, mistake)

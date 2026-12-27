"""练习：出题（命题 + 独立复核）、批改、分级提示、看解答。"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import prompts
from ..curriculum import Curriculum, Point, grade_name, stage_of
from ..llm import ChatModel, ask_json
from ..models import Attempt, Child, Exercise, Mistake
from . import mastery, review
from .answers import as_number, is_short, same_by_rules
from .errors import ServiceError

MAX_ROUNDS = 2


def clean_steps(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(step).strip() for step in value if str(step).strip()]
    if isinstance(value, str) and value.strip():
        return [line.strip() for line in value.splitlines() if line.strip()]
    return []


async def answers_match(model: ChatModel, stem: str, first: str, second: str) -> tuple[bool, str]:
    """先按规则比；规则判断不了的交给模型判断是不是同一个结果。"""
    if same_by_rules(first, second):
        return True, "答案一致"
    result = await ask_json(
        model,
        "judge",
        prompts.JUDGE,
        f"题目：{stem}\n答案A：{first}\n答案B：{second}",
        temperature=0,
        context={"a": first, "b": second},
    )
    return bool(result.get("same")), str(result.get("reason", ""))


def _brief(curriculum: Curriculum, point: Point) -> str:
    subject = curriculum.subjects[point.subject]
    return (
        f"地区：{subject.region}\n学段：{stage_of(point.grade)}\n年级：{grade_name(point.grade)}\n"
        f"学科：{subject.name}\n单元：{point.unit}\n知识点：{point.name}"
    )


async def create_exercise(
    db: Session,
    model: ChatModel,
    curriculum: Curriculum,
    child: Child,
    point: Point,
    difficulty: int,
    *,
    review_of: Mistake | None = None,
) -> Exercise:
    difficulty = min(5, max(1, difficulty))
    feedback = ""
    for _ in range(MAX_ROUNDS):
        request = f"{_brief(curriculum, point)}\n难度：{difficulty} 级（{prompts.DIFFICULTY[difficulty]}）"
        if review_of is not None:
            request += (
                "\n这是错题复习：请出一道和下面这道错题考查同一个知识点、但数字或情境不同的新题。"
                f"\n原错题：{review_of.stem}"
            )
        if feedback:
            request += f"\n上一稿没有通过复核：{feedback}。请重新命题。"
        draft = await ask_json(
            model,
            "setter",
            prompts.SETTER,
            request,
            temperature=0.8,
            context={"kp_name": point.name, "difficulty": difficulty},
        )
        stem = str(draft.get("stem", "")).strip()
        answer = str(draft.get("answer", "")).strip()
        if not stem or not answer:
            feedback = "缺少题干或答案"
            continue
        check = await ask_json(
            model,
            "solver",
            prompts.SOLVER,
            f"年级：{grade_name(point.grade)}\n题目：{stem}",
            temperature=0.1,
            context={"stem": stem},
        )
        if not check.get("ok"):
            feedback = f"复核老师认为题目有问题：{check.get('issue') or '条件不完整'}"
            continue
        same, reason = await answers_match(model, stem, answer, str(check.get("answer", "")))
        if not same:
            feedback = f"命题答案“{answer}”和复核答案“{check.get('answer')}”不一致（{reason}）"
            continue
        exercise = Exercise(
            child_id=child.id,
            subject=point.subject,
            kp_id=point.id,
            difficulty=difficulty,
            stem=stem,
            answer=answer,
            steps=clean_steps(draft.get("steps")),
            key_idea=str(draft.get("key_idea", "")).strip(),
            check_note="命题答案与独立复核答案一致",
            review_of=review_of.id if review_of is not None else None,
        )
        db.add(exercise)
        db.commit()
        return exercise
    raise ServiceError(f"这道题连续 {MAX_ROUNDS} 次没有通过核验，请稍后重试或换个知识点。原因：{feedback}")


async def grade(
    db: Session, model: ChatModel, child: Child, exercise: Exercise, answer: str
) -> dict:
    answer = answer.strip()
    if not answer:
        raise ServiceError("先写下你的答案再提交")
    if exercise.finished:
        raise ServiceError("这道题已经结束了，换一道新题吧")
    first_try = not db.scalar(select(func.count()).where(Attempt.exercise_id == exercise.id))

    numbers = as_number(exercise.answer) is not None and as_number(answer) is not None
    if (is_short(exercise.answer) or numbers) and same_by_rules(exercise.answer, answer):
        verdict, feedback, cause = "correct", "答对了！", ""
    elif numbers:
        # 参考答案和作答都是数：规则已经能判断，不用再调模型。
        verdict, feedback, cause = "wrong", "结果不对，再检查一下过程，或者点“提示”。", "结果错误"
    else:
        result = await ask_json(
            model,
            "grader",
            prompts.GRADER,
            f"题目：{exercise.stem}\n参考答案：{exercise.answer}\n参考步骤：{'；'.join(exercise.steps)}\n学生作答：{answer}",
            temperature=0.1,
            context={"reference": exercise.answer, "student": answer},
        )
        verdict = result.get("verdict") if result.get("verdict") in mastery.VERDICT_SCORE else "wrong"
        feedback = str(result.get("feedback", "")).strip() or "已批改"
        cause = str(result.get("mistake", "")).strip()

    db.add(
        Attempt(exercise_id=exercise.id, child_id=child.id, answer=answer, verdict=verdict, feedback=feedback)
    )
    mastery.record(
        db,
        child_id=child.id,
        kp_id=exercise.kp_id,
        subject=exercise.subject,
        score=mastery.score_for(verdict, exercise.hints_used),
    )
    if verdict == "correct":
        exercise.finished = True
    else:
        review.add_mistake(
            db,
            child_id=child.id,
            subject=exercise.subject,
            kp_ids=[exercise.kp_id],
            source="exercise",
            source_id=exercise.id,
            stem=exercise.stem,
            answer=exercise.answer,
            steps=exercise.steps,
            note=cause,
        )
    if exercise.review_of and first_try:
        source = db.get(Mistake, exercise.review_of)
        if source is not None:
            review.settle(source, verdict == "correct" and exercise.hints_used <= 1)
    db.commit()
    return {"verdict": verdict, "feedback": feedback, "finished": exercise.finished}


async def hint(db: Session, model: ChatModel, exercise: Exercise, level: int) -> str:
    if exercise.finished:
        raise ServiceError("这道题已经结束了")
    level = min(3, max(1, level))
    result = await ask_json(
        model,
        "hint",
        prompts.HINT,
        f"题目：{exercise.stem}\n参考答案（不能告诉学生）：{exercise.answer}\n"
        f"参考步骤：{'；'.join(exercise.steps)}\n需要的提示级别：{level}",
        temperature=0.4,
        context={"level": level},
    )
    exercise.hints_used = max(exercise.hints_used, level)
    db.commit()
    return str(result.get("hint", "")).strip() or "先把题目里的已知条件一条一条列出来。"


def reveal(db: Session, child: Child, exercise: Exercise) -> dict:
    solved = db.scalar(
        select(func.count()).where(Attempt.exercise_id == exercise.id, Attempt.verdict == "correct")
    )
    tried = db.scalar(select(func.count()).where(Attempt.exercise_id == exercise.id))
    if not solved and not exercise.revealed:
        mastery.record(
            db, child_id=child.id, kp_id=exercise.kp_id, subject=exercise.subject, score=0.0, weight=0.5
        )
        review.add_mistake(
            db,
            child_id=child.id,
            subject=exercise.subject,
            kp_ids=[exercise.kp_id],
            source="exercise",
            source_id=exercise.id,
            stem=exercise.stem,
            answer=exercise.answer,
            steps=exercise.steps,
            note="没做出来，看了解答",
        )
        if exercise.review_of and not tried:
            source = db.get(Mistake, exercise.review_of)
            if source is not None:
                review.settle(source, False)
    exercise.revealed = True
    exercise.finished = True
    db.commit()
    return {"answer": exercise.answer, "steps": exercise.steps, "key_idea": exercise.key_idea}

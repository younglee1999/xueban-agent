"""练习：出题（出题员出、验题员独立复核）、批改、分级提示、看解答、难度档升降。

模型调用全部经过 harness.invoke，输出先过 guards 把关。
"""

from __future__ import annotations

from functools import partial

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents import roles
from app.db.models import Attempt, Child, Exercise, Mistake
from app.harness import guards, mistakes, student_model
from app.harness.errors import Rejected, ServiceError
from app.harness.invoke import Harness
from app.harness.text import as_number, is_short, same_by_rules
from app.kb import Curriculum, Point, grade_name, stage_of

MAX_ROUNDS = 2


async def answers_match(
    h: Harness, stem: str, first: str, second: str, *, ref: str = "", tolerant: bool = False
) -> tuple[bool, str]:
    """先按规则比；规则判断不了的交给核对员判断是不是同一个结果。

    tolerant 为 True 时，核对员调用失败按“不一致”处理（交给后面的裁决），不让整个流程失败。
    """
    if same_by_rules(first, second):
        return True, "答案一致"
    extra = {"fallback": guards.judge_fallback} if tolerant else {}
    check = await h.call(
        roles.JUDGE,
        f"题目：{stem}\n答案A：{first}\n答案B：{second}",
        context={"a": first, "b": second},
        ref=ref,
        **extra,
    )
    return check.same, check.reason


def _brief(curriculum: Curriculum, point: Point) -> str:
    subject = curriculum.subjects[point.subject]
    return (
        f"学段：{stage_of(point.grade)}\n年级：{grade_name(point.grade)}\n"
        f"学科：{subject.name}\n单元：{point.unit}\n知识点：{point.name}"
    )


def default_difficulty(db: Session, child: Child, point: Point, review_of: Mistake | None) -> int:
    """没指定难度时：错题复习按原题的难度出变式题，否则按这个知识点当前的难度档。"""
    if review_of is not None and review_of.source == "exercise":
        original = db.get(Exercise, review_of.source_id)
        if original is not None:
            return original.difficulty
    return student_model.tier_of(db, child.id, point.id)


async def create_exercise(
    db: Session,
    h: Harness,
    curriculum: Curriculum,
    child: Child,
    point: Point,
    difficulty: int | None = None,
    *,
    review_of: Mistake | None = None,
) -> Exercise:
    if difficulty is None:
        difficulty = default_difficulty(db, child, point, review_of)
    difficulty = min(student_model.MAX_TIER, max(student_model.MIN_TIER, difficulty))
    ref = f"kp:{point.id}"
    feedback = ""
    for _ in range(MAX_ROUNDS):
        request = f"{_brief(curriculum, point)}\n难度：{difficulty} 级（{roles.DIFFICULTY[difficulty]}）"
        if review_of is not None:
            request += (
                "\n这是错题复习：请出一道和下面这道错题考查同一个知识点、但数字或情境不同的新题。"
                f"\n原错题：{review_of.stem}"
            )
        if feedback:
            request += f"\n上一稿没有通过复核：{feedback}。请重新命题。"
        try:
            draft = await h.call(
                roles.SETTER,
                request,
                context={"kp_name": point.name, "difficulty": difficulty},
                guard=guards.check_draft,
                ref=ref,
            )
        except Rejected as rejected:
            feedback = rejected.reason
            continue
        # 验题员只看题干，看不到出题员的答案。
        check = await h.call(
            roles.VERIFIER,
            f"年级：{grade_name(point.grade)}\n题目：{draft.stem}",
            context={"stem": draft.stem},
            guard=guards.check_solution,
            ref=ref,
        )
        if not check.ok:
            feedback = f"验题员认为题目有问题：{check.issue or '条件不完整'}"
            continue
        same, reason = await answers_match(h, draft.stem, draft.answer, check.answer, ref=ref)
        if not same:
            feedback = f"出题答案“{draft.answer}”和验题答案“{check.answer}”不一致（{reason}）"
            continue
        exercise = Exercise(
            child_id=child.id,
            subject=point.subject,
            kp_id=point.id,
            difficulty=difficulty,
            stem=draft.stem,
            answer=draft.answer,
            steps=draft.steps,
            key_idea=draft.key_idea,
            check_note="出题答案与验题员独立求解的答案一致",
            review_of=review_of.id if review_of is not None else None,
        )
        db.add(exercise)
        h.commit(db)
        return exercise
    raise ServiceError(f"这道题连续 {MAX_ROUNDS} 次没有通过核验，请稍后重试或换个知识点。原因：{feedback}")


async def grade(db: Session, h: Harness, child: Child, exercise: Exercise, answer: str) -> dict:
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
        result = await h.call(
            roles.GRADER,
            f"题目：{exercise.stem}\n参考答案：{exercise.answer}\n参考步骤：{'；'.join(exercise.steps)}\n学生作答：{answer}",
            context={"reference": exercise.answer, "student": answer},
            guard=partial(guards.check_grading, answer=exercise.answer, stem=exercise.stem),
            ref=f"exercise:{exercise.id}",
        )
        verdict, feedback, cause = result.verdict, result.feedback, result.mistake

    db.add(Attempt(exercise_id=exercise.id, child_id=child.id, answer=answer, verdict=verdict, feedback=feedback))
    student_model.record(
        db,
        child_id=child.id,
        kp_id=exercise.kp_id,
        subject=exercise.subject,
        score=student_model.score_for(verdict, exercise.hints_used),
    )
    tier_change = ""
    if verdict == "correct":
        exercise.finished = True
        outcome = student_model.INDEPENDENT if first_try and not exercise.hints_used else student_model.HELPED
        tier_change = student_model.move_tier(
            db, child_id=child.id, kp_id=exercise.kp_id, subject=exercise.subject,
            difficulty=exercise.difficulty, outcome=outcome,
        )
    else:
        mistakes.add_mistake(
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
            mistakes.settle(source, verdict == "correct" and exercise.hints_used <= 1)
    h.commit(db)
    return {"verdict": verdict, "feedback": feedback, "finished": exercise.finished, "tier_change": tier_change}


async def hint(db: Session, h: Harness, exercise: Exercise, level: int) -> str:
    if exercise.finished:
        raise ServiceError("这道题已经结束了")
    level = min(3, max(1, level))
    result = await h.call(
        roles.HINTER,
        f"题目：{exercise.stem}\n参考答案（不能告诉学生）：{exercise.answer}\n"
        f"参考步骤：{'；'.join(exercise.steps)}\n需要的提示级别：{level}",
        context={"level": level, "answer": exercise.answer},
        guard=partial(guards.check_hint, answer=exercise.answer, stem=exercise.stem, level=level),
        fallback=partial(guards.hint_fallback, level),
        ref=f"exercise:{exercise.id}",
    )
    exercise.hints_used = max(exercise.hints_used, level)
    exercise.last_hint = result.hint
    h.commit(db)
    return result.hint


def reveal(db: Session, child: Child, exercise: Exercise) -> dict:
    solved = db.scalar(
        select(func.count()).where(Attempt.exercise_id == exercise.id, Attempt.verdict == "correct")
    )
    tried = db.scalar(select(func.count()).where(Attempt.exercise_id == exercise.id))
    tier_change = ""
    if not solved and not exercise.revealed:
        student_model.record(
            db, child_id=child.id, kp_id=exercise.kp_id, subject=exercise.subject, score=0.0, weight=0.5
        )
        tier_change = student_model.move_tier(
            db, child_id=child.id, kp_id=exercise.kp_id, subject=exercise.subject,
            difficulty=exercise.difficulty, outcome=student_model.STUCK,
        )
        mistakes.add_mistake(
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
                mistakes.settle(source, False)
    exercise.revealed = True
    exercise.finished = True
    db.commit()
    return {"answer": exercise.answer, "steps": exercise.steps, "key_idea": exercise.key_idea, "tier_change": tier_change}

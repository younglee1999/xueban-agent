"""把关：模型只提议，代码决定用不用。文件后半部分是兜底：模型拿不出可用结果时顶上去的内容。

把关函数全部是纯函数，不调用模型、不碰数据库：
输入模型的提议，返回（最终结果, 改动说明列表）；改动说明为空表示原样采用。
越过底线、没法改写的（例如新题缺题干），抛 Rejected，由调用方决定重出还是报错。
"""

from __future__ import annotations

from app.agents.schemas import (
    AnswerCheck,
    DraftQuestion,
    GradingResult,
    Hint,
    ParentCardDraft,
    QuestionTag,
    Solution,
    TranscribedQuestion,
    TutorTurn,
)
from app.harness.errors import Rejected
from app.harness.text import normalize

VERDICTS = ("correct", "partial", "wrong")
MAX_STEPS = 12
MAX_REPLY = 400
MAX_EXPLAIN = 300
MAX_CARD_QUESTIONS = 3


def leaks_answer(text: str, answer: str, stem: str = "") -> bool:
    """这段话里是不是直接说出了最终答案。

    太短的答案（一个数字、一个字母）在正常讲解里也常出现；题目本身就含有的写法也不算泄露。
    这两种情况判断不了，宁可放过，不误伤正常的讲解。
    """
    target, said = normalize(answer), normalize(text)
    if len(target) < 2 or not said:
        return False
    if target in normalize(stem):
        return False
    return target in said


# ---------- 出题、解题 ----------


def check_draft(draft: DraftQuestion) -> tuple[DraftQuestion, list[str]]:
    if not draft.stem.strip() or not draft.answer.strip():
        raise Rejected("新题缺少题干或答案")
    changes: list[str] = []
    if len(draft.steps) > MAX_STEPS:
        draft = draft.model_copy(update={"steps": draft.steps[:MAX_STEPS]})
        changes.append(f"解题步骤超过 {MAX_STEPS} 步，已截断")
    return draft, changes


def check_solution(solution: Solution) -> tuple[Solution, list[str]]:
    if solution.ok and not solution.answer:
        fixed = solution.model_copy(update={"ok": False, "issue": solution.issue or "没有给出最终答案"})
        return fixed, ["声称解出了但没有给出答案，按没解出处理"]
    if len(solution.steps) > MAX_STEPS:
        return solution.model_copy(update={"steps": solution.steps[:MAX_STEPS]}), [f"解题步骤超过 {MAX_STEPS} 步，已截断"]
    return solution, []


# ---------- 批改、提示、辅导 ----------


def check_grading(result: GradingResult, *, answer: str, stem: str) -> tuple[GradingResult, list[str]]:
    changes: list[str] = []
    if result.verdict not in VERDICTS:
        changes.append(f"批改结论“{result.verdict or '空'}”不在 correct / partial / wrong 之内，按 wrong 处理")
        result = result.model_copy(update={"verdict": "wrong"})
    if result.verdict != "correct" and leaks_answer(result.feedback, answer, stem):
        changes.append("还没做对，评语里却直接写出了答案，已换成不含答案的评语")
        result = result.model_copy(update={"feedback": "还没完全对，再检查一下过程，或者点“提示”。"})
    if not result.feedback.strip():
        result = result.model_copy(update={"feedback": "答对了！" if result.verdict == "correct" else "再检查一下过程。"})
        changes.append("评语为空，补了一句")
    return result, changes


def check_hint(hint: Hint, *, answer: str, stem: str, level: int) -> tuple[Hint, list[str]]:
    if not hint.hint.strip():
        return Hint(hint=hint_text(level)), ["提示为空，用了预设提示"]
    if leaks_answer(hint.hint, answer, stem):
        return Hint(hint=hint_text(level)), ["提示里直接说出了最终答案，已换成预设提示"]
    return hint, []


def check_tutor(turn: TutorTurn, *, answer: str, stem: str, reveal: bool) -> tuple[TutorTurn, list[str]]:
    changes: list[str] = []
    reply = turn.reply
    if not reply.strip():
        reply = "我们换个角度想想：题目里哪个条件还没用上？"
        changes.append("回复为空，用了预设的话")
    elif not reveal and leaks_answer(reply, answer, stem):
        reply = "先别急着要答案，我们一步一步来：你觉得第一步应该先求什么？"
        changes.append("学生没有请求看解答，回复里却说出了答案，已替换")
    if len(reply) > MAX_REPLY:
        reply = reply[:MAX_REPLY] + "……"
        changes.append(f"回复超过 {MAX_REPLY} 字，已截断")
    return TutorTurn(reply=reply), changes


# ---------- 读题、标注 ----------


def check_reading(reading: TranscribedQuestion) -> tuple[TranscribedQuestion, list[str]]:
    if not reading.stem and not reading.unclear:
        fixed = reading.model_copy(update={"unclear": True, "note": reading.note or "没有读出题目文字"})
        return fixed, ["没有读出题目文字，标为看不清，请孩子核对"]
    return reading, []


def check_tagging(tag: QuestionTag, *, candidates: set[str], limit: int = 2) -> tuple[QuestionTag, list[str]]:
    changes: list[str] = []
    unknown = [kp for kp in tag.kp_ids if kp not in candidates]
    if unknown:
        changes.append(f"去掉了不在候选知识点里的编号：{'、'.join(unknown[:5])}")
    known = [kp for kp in dict.fromkeys(tag.kp_ids) if kp in candidates]
    if len(known) > limit:
        changes.append(f"知识点超过 {limit} 个，只保留前 {limit} 个")
        known = known[:limit]
    return QuestionTag(kp_ids=known), changes


# ---------- 家长提问卡 ----------


def check_parent_card(card: ParentCardDraft) -> tuple[ParentCardDraft, list[str]]:
    changes: list[str] = []
    usable = [q for q in card.questions if q.q]
    if len(usable) < len(card.questions):
        changes.append("去掉了没有问题文字的条目")
    if len(usable) > MAX_CARD_QUESTIONS:
        changes.append(f"问题超过 {MAX_CARD_QUESTIONS} 个，只保留前 {MAX_CARD_QUESTIONS} 个")
        usable = usable[:MAX_CARD_QUESTIONS]
    if not usable:
        raise Rejected("提问卡里没有可用的问题")
    explain = card.explain
    if len(explain) > MAX_EXPLAIN:
        explain = explain[:MAX_EXPLAIN] + "……"
        changes.append(f"说明超过 {MAX_EXPLAIN} 字，已截断")
    return ParentCardDraft(explain=explain, questions=usable), changes


# ---------- 兜底 ----------

_HINTS = {
    1: "先想一想：题目已知什么？要求什么？把已知条件一条一条列出来。",
    2: "想想这类题一般用什么方法，和课本上哪个例题最像？",
    3: "先把最关键的那个量求出来，再一步一步往下推。",
}


def hint_text(level: int) -> str:
    return _HINTS.get(level, _HINTS[3])


def hint_fallback(level: int) -> Hint:
    return Hint(hint=hint_text(level))


def reading_fallback() -> TranscribedQuestion:
    return TranscribedQuestion(stem="", unclear=True, note="没能识别图片里的题目，请对照照片把题目文字输入进来")


def tagging_fallback() -> QuestionTag:
    return QuestionTag(kp_ids=[])


def solving_fallback() -> Solution:
    return Solution(ok=False, issue="解题时模型调用失败")


def judge_fallback() -> AnswerCheck:
    return AnswerCheck(same=False, reason="自动比对失败")


def tutor_fallback(*, reveal: bool, answer: str, steps: list[str]) -> TutorTurn:
    if reveal and answer:
        body = "；".join(steps) if steps else "（没有记下步骤）"
        return TutorTurn(reply=f"老师这会儿连不上，先看参考解答：{body}。最终答案：{answer}。")
    return TutorTurn(reply="老师这会儿有点忙，你先说说自己的思路：第一步打算怎么做？")

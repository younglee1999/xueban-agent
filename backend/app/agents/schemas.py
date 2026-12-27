"""每个角色要交的输出格式。

模型回来的 JSON 先按这里的格式校验、整理（多余字段丢掉，数字转成文字，步骤统一成列表），
校验不过就当作这次调用失败，由 harness.invoke 决定重试还是兜底。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _lines(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    return []


class _Output(BaseModel):
    model_config = ConfigDict(extra="ignore")


class DraftQuestion(_Output):
    """出题员：一道新题和它的参考解答。"""

    stem: str = ""
    answer: str = ""
    steps: list[str] = []
    key_idea: str = ""

    _texts = field_validator("stem", "answer", "key_idea", mode="before")(_text)
    _steps = field_validator("steps", mode="before")(_lines)


class Solution(_Output):
    """验题员 / 解题员：独立解一道题。解不了时 ok 为 False，issue 写原因。"""

    ok: bool = False
    answer: str = ""
    steps: list[str] = []
    key_idea: str = ""
    issue: str = ""

    _texts = field_validator("answer", "key_idea", "issue", mode="before")(_text)
    _steps = field_validator("steps", mode="before")(_lines)


class Arbitration(Solution):
    """裁决员：两份答案不一致时，第三次独立求解并指出谁对。"""

    which: str = ""

    _which = field_validator("which", mode="before")(_text)


class AnswerCheck(_Output):
    """核对员：两个写法不同的答案是不是同一个结果。"""

    same: bool = False
    reason: str = ""

    _reason = field_validator("reason", mode="before")(_text)


class GradingResult(_Output):
    """批改员：correct / partial / wrong，加给学生的话和错因。"""

    verdict: str = ""
    feedback: str = ""
    mistake: str = ""

    _texts = field_validator("verdict", "feedback", "mistake", mode="before")(_text)


class Hint(_Output):
    hint: str = ""

    _hint = field_validator("hint", mode="before")(_text)


class TranscribedQuestion(_Output):
    """录入员：照片里的题目文字。"""

    stem: str = ""
    unclear: bool = False
    note: str = ""

    _texts = field_validator("stem", "note", mode="before")(_text)


class QuestionTag(_Output):
    """标注员：题目考查的知识点编号。"""

    kp_ids: list[str] = []

    @field_validator("kp_ids", mode="before")
    @classmethod
    def _ids(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            value = [value]
        return [str(item).strip() for item in value or [] if str(item).strip()]


class TutorTurn(_Output):
    """教练：这一轮对学生说的话。"""

    reply: str = ""

    _reply = field_validator("reply", mode="before")(_text)


class CardQuestion(_Output):
    q: str = ""
    expect: list[str] = []
    if_stuck: str = ""

    _texts = field_validator("q", "if_stuck", mode="before")(_text)
    _expect = field_validator("expect", mode="before")(_lines)


class ParentCardDraft(_Output):
    """提问卡编写员：给家长的说明和可以问孩子的小问题。"""

    explain: str = ""
    questions: list[CardQuestion] = []

    _explain = field_validator("explain", mode="before")(_text)

    @field_validator("questions", mode="before")
    @classmethod
    def _questions(cls, value: Any) -> list:
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, dict | CardQuestion)]


class Ping(_Output):
    ok: bool = False

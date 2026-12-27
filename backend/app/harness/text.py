"""答案比对：先用规则判断，判断不了再交给模型。"""

from __future__ import annotations

import re
from fractions import Fraction

_WIDE = "０１２３４５６７８９．，：；（）＋－×÷／＝％　"
_NARROW = "0123456789.,:;()+-*//=% "
_TABLE = {ord(w): n for w, n in zip(_WIDE, _NARROW, strict=True)}
_PREFIX = re.compile(r"^(答案|答|解|结果)[:：]?")
_TAIL = "。．.;；,，"


def normalize(text: str) -> str:
    value = (text or "").translate(_TABLE).strip()
    value = _PREFIX.sub("", value)
    value = re.sub(r"\s+", "", value).lower()
    return value.rstrip(_TAIL)


def as_number(text: str) -> Fraction | None:
    value = normalize(text)
    if not value:
        return None
    percent = value.endswith("%")
    if percent:
        value = value[:-1]
    try:
        number = Fraction(value)
    except (ValueError, ZeroDivisionError):
        return None
    return number / 100 if percent else number


def same_by_rules(left: str, right: str) -> bool:
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return False
    if a == b:
        return True
    x, y = as_number(a), as_number(b)
    return x is not None and y is not None and x == y


def is_short(text: str) -> bool:
    """短答案（数字、选项、单词）可以直接用规则判对错，不用调模型。"""
    return len(normalize(text)) <= 12

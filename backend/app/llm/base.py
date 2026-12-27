"""模型接口的基类与 JSON 解析。

所有模型（真实接口、离线模拟）都实现 ChatModel.chat：收一组消息，回一段文字。
业务代码不直接调用这里，而是走 harness.invoke 这个统一入口。
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.llm.types import LLMError


class ChatModel:
    is_mock = False
    vision = False

    async def chat(
        self,
        task: str,
        messages: list[dict],
        *,
        json_mode: bool,
        temperature: float,
        context: dict,
    ) -> str:
        raise NotImplementedError


def parse_json(text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.MULTILINE).strip()
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise LLMError("模型没有按要求返回 JSON") from None
        try:
            value = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as error:
            raise LLMError("模型没有按要求返回 JSON") from error
    if not isinstance(value, dict):
        raise LLMError("模型返回的 JSON 不是对象")
    return value


async def ask_json(
    model: ChatModel,
    task: str,
    system: str,
    user: str,
    *,
    temperature: float = 0.3,
    context: dict | None = None,
    images: list[str] | None = None,
) -> dict:
    """发一次请求并解析 JSON；格式不对时带着提醒再试一次。"""
    content: Any = user
    if images:
        content = [{"type": "text", "text": user}] + [
            {"type": "image_url", "image_url": {"url": url}} for url in images
        ]
    messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]
    for attempt in range(2):
        text = await model.chat(task, messages, json_mode=True, temperature=temperature, context=context or {})
        try:
            return parse_json(text)
        except LLMError:
            if attempt == 1:
                raise
            messages = messages + [
                {"role": "assistant", "content": text},
                {"role": "user", "content": "请只输出一个合法的 JSON 对象，不要输出其他文字。"},
            ]
    raise LLMError("模型没有按要求返回 JSON")

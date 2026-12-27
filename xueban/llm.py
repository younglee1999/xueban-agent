"""大模型接入：OpenAI 兼容接口；没有配置密钥时使用离线模拟模型，便于体验和测试。"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import random
import re
import socket
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from .services.answers import normalize, same_by_rules


class LLMError(Exception):
    """模型调用失败。错误信息会直接展示给用户。"""


@dataclass
class ModelConfig:
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    vision: bool = True

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.model and self.api_key)


PRIVATE_URL_MESSAGE = "接口地址不能指向本机或内网地址（本地部署如需使用本地模型，请设置 XUEBAN_ALLOW_PRIVATE_MODEL_URL=1）"


def _is_private(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not ip.is_global or ip.is_multicast


def model_url_problem(url: str, allow_private: bool) -> str | None:
    """检查接口地址的格式和字面上的主机名；有问题返回给用户看的说明，没问题返回 None。"""
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - 端口不合法时这里会抛 ValueError
    except ValueError:
        return "接口地址格式不正确"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "接口地址要以 http:// 或 https:// 开头"
    if allow_private:
        return None
    host = parts.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return PRIVATE_URL_MESSAGE
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    return PRIVATE_URL_MESSAGE if _is_private(ip) else None


async def ensure_public_host(url: str, allow_private: bool) -> None:
    """调用前解析域名，确认不会连到本机或内网（防止被用来探测内网服务）。"""
    problem = model_url_problem(url, allow_private)
    if problem:
        raise LLMError(problem)
    if allow_private:
        return
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except OSError as error:
        raise LLMError("无法解析接口地址的域名") from error
    for info in infos:
        if _is_private(ipaddress.ip_address(str(info[4][0]).split("%")[0])):
            raise LLMError(PRIVATE_URL_MESSAGE)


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


class OpenAICompatModel(ChatModel):
    def __init__(self, config: ModelConfig, timeout: float = 180.0, *, allow_private: bool = False) -> None:
        self.config = config
        self.vision = config.vision
        self.timeout = timeout
        self.allow_private = allow_private

    async def chat(self, task, messages, *, json_mode, temperature, context) -> str:
        await ensure_public_host(self.config.base_url, self.allow_private)
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self.config.api_key}"}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(url, json=payload, headers=headers)
                if response.status_code == 400 and json_mode and "response_format" in response.text:
                    # 少数接口不支持 JSON 模式：去掉这个参数再试一次，靠提示词约束格式。
                    payload.pop("response_format")
                    response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as error:
            raise LLMError(f"连接模型接口失败：{type(error).__name__}") from error
        if response.status_code >= 400:
            raise LLMError(f"模型接口返回 {response.status_code}：{response.text[:200]}")
        try:
            return response.json()["choices"][0]["message"].get("content") or ""
        except (ValueError, KeyError, IndexError) as error:
            raise LLMError("模型接口返回的格式无法识别") from error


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
        text = await model.chat(
            task, messages, json_mode=True, temperature=temperature, context=context or {}
        )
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


# ---------- 离线模拟模型 ----------

_EXPR = re.compile(r"(-?\d+(?:\.\d+)?)\s*([+\-×x*÷/])\s*(-?\d+(?:\.\d+)?)")


def _calc(text: str) -> str | None:
    match = _EXPR.search(normalize(text).replace("×", "*").replace("÷", "/"))
    if not match:
        return None
    left, op, right = float(match.group(1)), match.group(2), float(match.group(3))
    if op == "+":
        value = left + right
    elif op == "-":
        value = left - right
    elif op in "*x":
        value = left * right
    else:
        if right == 0:
            return None
        value = left / right
    return str(int(value)) if value == int(value) else f"{value:.4g}"


@dataclass
class MockModel(ChatModel):
    """不联网的模拟模型：只会出、解简单算式，用来体验流程和跑测试。"""

    seed: int | None = None
    rng: random.Random = field(init=False)

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)

    is_mock = True
    vision = False

    async def chat(self, task, messages, *, json_mode, temperature, context) -> str:
        return json.dumps(self._answer(task, context), ensure_ascii=False)

    def _answer(self, task: str, c: dict) -> dict:
        if task == "setter":
            top = 10 * (int(c.get("difficulty", 2)) + 1)
            a, b = self.rng.randint(2, top), self.rng.randint(2, top)
            op = self.rng.choice(["+", "-", "×"])
            answer = _calc(f"{a}{op}{b}")
            return {
                "stem": f"计算：{a} {op} {b} = ？（模拟题，知识点：{c.get('kp_name', '练习')}）",
                "answer": answer,
                "steps": [f"按{'加' if op == '+' else '减' if op == '-' else '乘'}法计算", f"结果是 {answer}"],
                "key_idea": "按运算法则直接计算",
            }
        if task in ("solver", "arbiter"):
            answer = _calc(c.get("stem", ""))
            if answer is None:
                return {"ok": False, "issue": "模拟模型只会计算简单算式，请在“设置”里接入真实大模型"}
            return {"ok": True, "answer": answer, "steps": [f"计算得 {answer}"], "key_idea": "直接计算"}
        if task == "judge":
            same = same_by_rules(c.get("a", ""), c.get("b", ""))
            return {"same": same, "reason": "两个答案一致" if same else "两个答案不同"}
        if task == "grader":
            right = same_by_rules(c.get("reference", ""), c.get("student", ""))
            return {
                "verdict": "correct" if right else "wrong",
                "feedback": "答对了，思路清楚！" if right else "结果不对，检查一下计算过程。",
                "mistake": "" if right else "计算错误",
            }
        if task == "hint":
            level = int(c.get("level", 1))
            hints = {
                1: "先想一想：题目已知什么？要求什么？",
                2: "试着按运算顺序一步一步写出来。",
                3: "关键一步：把两个数按题目里的运算符号算出来。",
            }
            return {"hint": hints.get(level, hints[3])}
        if task == "reader":
            return {"stem": "", "unclear": True, "note": "模拟模型不能识别图片，请手动输入题目文字"}
        if task == "tagger":
            return {"kp_ids": list(c.get("candidates", []))[:1]}
        if task == "tutor":
            if c.get("reveal"):
                return {"reply": f"好，我们一起看解答。最终答案是 {c.get('answer') or '（暂无参考答案）'}，每一步都对照着看看。"}
            return {"reply": "我们一起来想：这道题已知什么、要求什么？你先说说第一步打算怎么做。"}
        if task == "parent_card":
            name = c.get("kp_name") or "这个知识点"
            return {
                "explain": f"“{name}”是孩子最近练习中出错的地方。家长不用会解题，按下面的问题问孩子，听他能不能说清楚理由就行。",
                "questions": [
                    {
                        "q": f"你能用自己的话说说“{name}”是什么意思吗？",
                        "expect": ["能说出基本含义", "能举一个例子"],
                        "if_stuck": "让孩子翻到课本对应那一节，读一遍再说。",
                    },
                    {
                        "q": "上次那道错题，你觉得自己是哪一步出了问题？",
                        "expect": ["能指出具体哪一步", "知道正确做法"],
                        "if_stuck": "陪孩子把那道题的解答一步一步对一遍。",
                    },
                ],
            }
        if task == "ping":
            return {"ok": True}
        return {}

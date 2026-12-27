"""OpenAI 兼容接口（DeepSeek、智谱、通义等），以及接口地址的安全检查。"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.llm.base import ChatModel
from app.llm.types import LLMError, ModelConfig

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
        raise LLMError("无法解析接口地址的域名", retryable=True) from error
    for info in infos:
        if _is_private(ipaddress.ip_address(str(info[4][0]).split("%")[0])):
            raise LLMError(PRIVATE_URL_MESSAGE)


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
            raise LLMError(f"连接模型接口失败：{type(error).__name__}", retryable=True) from error
        if response.status_code >= 400:
            retryable = response.status_code == 429 or response.status_code >= 500
            raise LLMError(f"模型接口返回 {response.status_code}：{response.text[:200]}", retryable=retryable)
        try:
            return response.json()["choices"][0]["message"].get("content") or ""
        except (ValueError, KeyError, IndexError) as error:
            raise LLMError("模型接口返回的格式无法识别") from error

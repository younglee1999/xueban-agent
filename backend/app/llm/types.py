"""模型接口公用的类型。"""

from __future__ import annotations

from dataclasses import dataclass


class LLMError(Exception):
    """模型调用失败。错误信息会直接展示给用户。

    retryable 为 True 表示等一等再试多半能好（超时、连不上、限流、服务端 5xx），
    统一入口 harness.invoke 会据此退避重试。
    """

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class ModelConfig:
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    vision: bool = True

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.model and self.api_key)

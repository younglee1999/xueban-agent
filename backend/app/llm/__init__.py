"""模型接入：OpenAI 兼容接口；没有配置密钥时使用离线模拟模型，便于体验和测试。"""

from app.llm.base import ChatModel, ask_json, parse_json
from app.llm.mock import MockModel
from app.llm.openai_compat import OpenAICompatModel, ensure_public_host, model_url_problem
from app.llm.types import LLMError, ModelConfig

__all__ = [
    "ChatModel",
    "LLMError",
    "MockModel",
    "ModelConfig",
    "OpenAICompatModel",
    "ask_json",
    "ensure_public_host",
    "model_url_problem",
    "parse_json",
]

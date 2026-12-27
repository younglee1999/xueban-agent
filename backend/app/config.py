"""运行配置：全部来自环境变量，不写死在代码里。"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

# 工程根目录（backend/ 的上一级）：data/ 和 frontend/ 都在这里。
ROOT = Path(__file__).resolve().parents[2]


def _flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    data_dir: Path
    database_url: str
    secret_key: str
    secure_cookie: bool
    session_days: int
    allow_signup: bool
    # 是否允许模型接口地址指向本机或内网（如本地 Ollama）。公网部署保持关闭，防止被用来探测内网。
    allow_private_model_url: bool = False

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @classmethod
    def from_env(cls) -> Settings:
        data_dir = Path(os.environ.get("XUEBAN_DATA_DIR") or ROOT / "data")
        data_dir.mkdir(parents=True, exist_ok=True)
        database_url = os.environ.get("XUEBAN_DATABASE_URL") or (
            f"sqlite:///{(data_dir / 'xueban.db').as_posix()}"
        )
        return cls(
            data_dir=data_dir,
            database_url=database_url,
            secret_key=os.environ.get("XUEBAN_SECRET_KEY") or _local_secret(data_dir),
            secure_cookie=_flag("XUEBAN_SECURE_COOKIE", False),
            session_days=int(os.environ.get("XUEBAN_SESSION_DAYS", "14")),
            allow_signup=_flag("XUEBAN_ALLOW_SIGNUP", True),
            allow_private_model_url=_flag("XUEBAN_ALLOW_PRIVATE_MODEL_URL", False),
        )


def _local_secret(data_dir: Path) -> str:
    """本地开发时没配置密钥，就在数据目录里生成一份并保存。公网部署必须用环境变量显式配置。"""
    path = data_dir / "secret.key"
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    value = secrets.token_urlsafe(48)
    path.write_text(value, encoding="utf-8")
    return value

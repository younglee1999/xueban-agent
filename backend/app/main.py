"""应用入口：在 backend/ 目录下运行 uvicorn app.main:create_app --factory"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import ROOT, Settings
from app.db import make_engine, make_sessionmaker
from app.db.migrations import upgrade
from app.harness.errors import ServiceError
from app.kb import Curriculum
from app.llm import ChatModel, LLMError
from app.routers import account, ask, children, creation, parent, practice, quota
from app.security import KeyBox

FRONTEND_DIR = ROOT / "frontend"

logger = logging.getLogger("xueban")


def create_app(settings: Settings | None = None, model_override: ChatModel | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = make_engine(settings.database_url)
    added = upgrade(engine)
    if added:
        logger.info("数据库已自动补列：%s", "、".join(added))

    app = FastAPI(title="问号岛 · AI 辅助", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessions = make_sessionmaker(engine)
    app.state.keybox = KeyBox(settings.secret_key)
    app.state.curriculum = Curriculum("henan")
    app.state.model_override = model_override

    @app.exception_handler(ServiceError)
    async def _service_error(_request: Request, error: ServiceError):
        return JSONResponse(status_code=400, content={"detail": str(error)})

    @app.exception_handler(LLMError)
    async def _llm_error(_request: Request, error: LLMError):
        return JSONResponse(status_code=502, content={"detail": f"大模型调用失败：{error}"})

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__}

    for module in (account, children, practice, ask, parent, creation, quota):
        app.include_router(module.router)

    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
    return app

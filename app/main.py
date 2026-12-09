from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from app.api.routes_chat import router as chat_router
from app.api.routes_health import router as health_router
from app.api.routes_memory import router as memory_router
from app.api.routes_sessions import router as sessions_router
from app.core.config import Settings
from app.core.llm_client import build_local_chat_client
from app.memory.db import init_db, run_db
from app.memory.memory_store import MemoryStore
from app.memory.session_store import SessionStore


def create_app(
    settings: Settings | None = None,
    chat_client: Any | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings()

    # Initialize directories, SQLite WAL tables, and local LLM adapter once on startup.
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved_settings.ensure_data_dirs()
        db_path = resolved_settings.data_dir / "ai_agent.db"
        await run_db(init_db, db_path)
        app.state.session_store = SessionStore(db_path)
        app.state.memory_store = MemoryStore(db_path)
        if getattr(app.state, "chat_client", None) is None:
            app.state.chat_client = build_local_chat_client(resolved_settings)
        yield

    application = FastAPI(
        title="ai_agent Headless Personal AI Assistant",
        version="0.1.0",
        lifespan=lifespan,
    )
    db_file = resolved_settings.data_dir / "ai_agent.db"
    application.state.settings = resolved_settings
    application.state.chat_client = chat_client
    application.state.session_store = SessionStore(db_file)
    application.state.memory_store = MemoryStore(db_file)

    application.include_router(health_router)
    application.include_router(chat_router)
    application.include_router(sessions_router)
    application.include_router(memory_router)
    return application


app = create_app()

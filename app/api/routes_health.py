from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.api.deps import get_settings
from app.api.schemas import HealthResponse
from app.core.config import Settings
from app.core.llm_client import check_local_llm_health
from app.memory.db import connect_db, run_db

router = APIRouter(tags=["system"])


def _probe_sqlite(Settings_obj: Settings) -> bool:
    try:
        with connect_db(Settings_obj.data_dir / "ai_agent.db") as conn:
            conn.execute("SELECT 1;").fetchone()
        return True
    except sqlite3.Error:
        return False


@router.get("/health", response_model=HealthResponse)
async def health_check(settings: Settings = Depends(get_settings)) -> HealthResponse:
    sqlite_ok = await run_db(_probe_sqlite, settings)
    llm_info = await check_local_llm_health(settings)
    overall = (
        "ok"
        if sqlite_ok and llm_info.get("reachable") and llm_info.get("chat_model_ready")
        else "degraded"
    )
    return HealthResponse(status=overall, sqlite_ready=sqlite_ok, llm=llm_info)

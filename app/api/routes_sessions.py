from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import get_current_user, get_session_store, get_settings
from app.api.schemas import SessionDetailDTO, SessionItemDTO
from app.core.config import Settings
from app.memory.db import connect_db, init_db, run_db
from app.memory.session_store import SessionStore
from app.security.access_policy import Principal

router = APIRouter(prefix="/api/v1")


class TaskItemDTO(BaseModel):
    id: int
    title: str
    status: Literal["pending", "done"] = "pending"
    due_date: str = ""
    created_at: str
    updated_at: str


class CreateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    due_date: str = Field(default="", max_length=32)


class UpdateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["pending", "done"]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@router.get("/sessions", response_model=list[SessionItemDTO], tags=["sessions"])
async def list_sessions(
    user: Principal = Depends(get_current_user),
    store: SessionStore = Depends(get_session_store),
) -> list[SessionItemDTO]:
    items = await store.list_for_user(user.user_id)
    return [SessionItemDTO(**item) for item in items]


@router.get("/sessions/{session_id}", response_model=SessionDetailDTO, tags=["sessions"])
async def get_session(
    session_id: str,
    user: Principal = Depends(get_current_user),
    store: SessionStore = Depends(get_session_store),
) -> SessionDetailDTO:
    try:
        detail = await store.get_for_user(session_id, user.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    return SessionDetailDTO(**detail)


@router.delete("/sessions/{session_id}", tags=["sessions"])
async def delete_session(
    session_id: str,
    user: Principal = Depends(get_current_user),
    store: SessionStore = Depends(get_session_store),
) -> dict[str, object]:
    try:
        deleted = await store.delete_for_user(session_id, user.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    return {"deleted": True, "session_id": session_id}


@router.get("/tasks", response_model=list[TaskItemDTO], tags=["tasks"])
async def list_user_tasks(
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> list[TaskItemDTO]:
    db_path = settings.data_dir / "ai_agent.db"

    def _query() -> list[dict[str, object]]:
        init_db(db_path)
        with connect_db(db_path) as conn:
            rows = conn.execute(
                "SELECT id, title, status, due_date, created_at, updated_at FROM tasks "
                "WHERE user_id = ? "
                "ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, "
                "CASE WHEN due_date = '' THEN '9999-99-99' ELSE due_date END ASC, id DESC",
                (user.user_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    items = await run_db(_query)
    return [TaskItemDTO(**item) for item in items]


@router.post(
    "/tasks",
    response_model=TaskItemDTO,
    status_code=status.HTTP_201_CREATED,
    tags=["tasks"],
)
async def create_user_task(
    req: CreateTaskRequest,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> TaskItemDTO:
    clean_title = req.title.strip()
    if not clean_title:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Task title cannot be empty",
        )
    clean_due = req.due_date.strip()
    now = _utc_now_iso()
    db_path = settings.data_dir / "ai_agent.db"

    def _insert() -> dict[str, object]:
        init_db(db_path)
        with connect_db(db_path) as conn:
            cur = conn.execute(
                "INSERT INTO tasks (user_id, title, status, due_date, created_at, updated_at) "
                "VALUES (?, ?, 'pending', ?, ?, ?)",
                (user.user_id, clean_title, clean_due, now, now),
            )
            conn.commit()
            new_id = int(cur.lastrowid or 0)
        return {
            "id": new_id,
            "title": clean_title,
            "status": "pending",
            "due_date": clean_due,
            "created_at": now,
            "updated_at": now,
        }

    created = await run_db(_insert)
    return TaskItemDTO(**created)


@router.patch("/tasks/{task_id}", response_model=TaskItemDTO, tags=["tasks"])
async def update_user_task(
    task_id: int,
    req: UpdateTaskRequest,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> TaskItemDTO:
    now = _utc_now_iso()
    db_path = settings.data_dir / "ai_agent.db"

    def _update() -> dict[str, object] | None:
        init_db(db_path)
        with connect_db(db_path) as conn:
            cur = conn.execute(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                (req.status, now, task_id, user.user_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT id, title, status, due_date, created_at, updated_at FROM tasks "
                "WHERE id = ? AND user_id = ?",
                (task_id, user.user_id),
            ).fetchone()
            return dict(row) if row is not None else None

    updated = await run_db(_update)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return TaskItemDTO(**updated)


@router.delete("/tasks/{task_id}", tags=["tasks"])
async def delete_user_task(
    task_id: int,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    db_path = settings.data_dir / "ai_agent.db"

    def _delete() -> bool:
        init_db(db_path)
        with connect_db(db_path) as conn:
            cur = conn.execute(
                "DELETE FROM tasks WHERE id = ? AND user_id = ?",
                (task_id, user.user_id),
            )
            conn.commit()
            return cur.rowcount > 0

    if not await run_db(_delete):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return {"deleted": True, "task_id": task_id}

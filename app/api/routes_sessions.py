from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_current_user, get_session_store, get_settings
from app.api.schemas import (
    CreateTaskRequest,
    SessionDetailDTO,
    SessionItemDTO,
    TaskItemDTO,
    UpdateTaskRequest,
)
from app.core.config import Settings
from app.memory.session_store import SessionStore
from app.security.access_policy import Principal
from app.tools.tasks_time import (
    create_task_for_user,
    delete_task_for_user,
    list_tasks_for_user,
    update_task_status_for_user,
)

router = APIRouter(prefix="/api/v1")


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
    items = await list_tasks_for_user(settings.data_dir / "ai_agent.db", user.user_id)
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
    try:
        created = await create_task_for_user(
            settings.data_dir / "ai_agent.db",
            user.user_id,
            title=req.title,
            due_date=req.due_date,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Task title cannot be empty",
        ) from exc
    return TaskItemDTO(**created)


@router.patch("/tasks/{task_id}", response_model=TaskItemDTO, tags=["tasks"])
async def update_user_task(
    task_id: int,
    req: UpdateTaskRequest,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> TaskItemDTO:
    updated = await update_task_status_for_user(
        settings.data_dir / "ai_agent.db",
        user.user_id,
        task_id=task_id,
        task_status=req.status,
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return TaskItemDTO(**updated)


@router.delete("/tasks/{task_id}", tags=["tasks"])
async def delete_user_task(
    task_id: int,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    deleted = await delete_task_for_user(
        settings.data_dir / "ai_agent.db",
        user.user_id,
        task_id=task_id,
    )
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return {"deleted": True, "task_id": task_id}

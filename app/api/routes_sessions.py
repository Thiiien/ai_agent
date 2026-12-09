from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_current_user, get_session_store
from app.api.schemas import SessionDetailDTO, SessionItemDTO
from app.memory.session_store import SessionStore
from app.security.access_policy import Principal

router = APIRouter(prefix="/api/v1/sessions", tags=["sessions"])


@router.get("", response_model=list[SessionItemDTO])
async def list_sessions(
    user: Principal = Depends(get_current_user),
    store: SessionStore = Depends(get_session_store),
) -> list[SessionItemDTO]:
    items = await store.list_for_user(user.user_id)
    return [SessionItemDTO(**item) for item in items]


@router.get("/{session_id}", response_model=SessionDetailDTO)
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


@router.delete("/{session_id}")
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

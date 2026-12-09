from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_current_user, get_memory_store
from app.api.schemas import MemoryFactDTO, MemoryOverviewDTO, MemoryUpsertRequest
from app.memory.memory_store import MemoryStore
from app.security.access_policy import Principal

router = APIRouter(prefix="/api/v1/memory", tags=["memory"])


@router.get("", response_model=MemoryOverviewDTO)
async def get_memories(
    q: str = Query(default="", max_length=256),
    user: Principal = Depends(get_current_user),
    store: MemoryStore = Depends(get_memory_store),
) -> MemoryOverviewDTO:
    profile = await store.get_profile(user.user_id)
    rows = (
        await store.recall_facts(user.user_id, q, limit=20)
        if q.strip()
        else await store.list_facts(user.user_id, limit=50)
    )
    return MemoryOverviewDTO(
        profile=profile,
        facts=[MemoryFactDTO(**row) for row in rows],
    )


@router.post("")
async def upsert_memory(
    req: MemoryUpsertRequest,
    user: Principal = Depends(get_current_user),
    store: MemoryStore = Depends(get_memory_store),
) -> dict[str, object]:
    result: dict[str, object] = {}
    if req.profile is not None:
        result["profile"] = await store.upsert_profile(user.user_id, req.profile)
    if req.fact is not None and req.fact.strip():
        mem_id, created = await store.remember_fact(user.user_id, req.category, req.fact)
        result["memory_id"] = mem_id
        result["created"] = created
    return result


@router.delete("/{memory_id}")
async def delete_memory(
    memory_id: int,
    user: Principal = Depends(get_current_user),
    store: MemoryStore = Depends(get_memory_store),
) -> dict[str, object]:
    if memory_id <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="memory_id must be positive",
        )
    deleted = await store.forget_fact(user.user_id, memory_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory not found")
    return {"deleted": True, "memory_id": memory_id}

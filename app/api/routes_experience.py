from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import get_experience_store, get_receipt_ledger, require_owner
from app.experience.store import (
    MAX_CUE_CHARS,
    MAX_DOMAIN_CHARS,
    MAX_EVIDENCE_CHARS,
    MAX_LESSON_CHARS,
    MAX_TOOL_NAME_CHARS,
    ExperienceStore,
)
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger
from app.voice_station.shared_room import SHARED_ROOM_USER_ID

router = APIRouter(prefix="/api/v1/owner/experience/lessons", tags=["experience-library"])


def _require_direct_owner(owner: Principal = Depends(require_owner)) -> Principal:
    if not (
        owner.is_owner
        and owner.user_id != SHARED_ROOM_USER_ID
        and owner.impersonated_by is None
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct Owner privilege required for Experience Library",
        )
    return owner


class CreateExperienceLessonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str = Field(default="general", min_length=1, max_length=MAX_DOMAIN_CHARS)
    cue: str = Field(min_length=1, max_length=MAX_CUE_CHARS)
    lesson: str = Field(min_length=1, max_length=MAX_LESSON_CHARS)
    evidence: str = Field(default="", max_length=MAX_EVIDENCE_CHARS)
    source: Literal["owner_manual", "owner_chat"] = "owner_manual"
    status: Literal["pending", "active"] = "pending"
    tool_name: str = Field(default="", max_length=MAX_TOOL_NAME_CHARS)


class UpdateExperienceLessonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str | None = Field(default=None, min_length=1, max_length=MAX_DOMAIN_CHARS)
    cue: str | None = Field(default=None, min_length=1, max_length=MAX_CUE_CHARS)
    lesson: str | None = Field(default=None, min_length=1, max_length=MAX_LESSON_CHARS)
    evidence: str | None = Field(default=None, max_length=MAX_EVIDENCE_CHARS)
    tool_name: str | None = Field(default=None, max_length=MAX_TOOL_NAME_CHARS)


class ExperienceDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=500)


@router.get("")
async def list_experience_lessons(
    status_filter: Literal["pending", "active", "rejected"] | None = Query(
        default=None, alias="status"
    ),
    domain: str | None = Query(default=None, max_length=MAX_DOMAIN_CHARS),
    q: str | None = Query(default=None, max_length=240),
    limit: int = Query(default=100, ge=1, le=500),
    _owner: Principal = Depends(_require_direct_owner),
    store: ExperienceStore = Depends(get_experience_store),
) -> dict[str, Any]:
    lessons, counts = await store.list_lessons(
        status=status_filter,
        domain=domain,
        q=q,
        limit=limit,
    )
    return {
        "lessons": lessons,
        "counts": counts,
        "index_path": str(store.index_path),
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_experience_lesson(
    req: CreateExperienceLessonRequest,
    owner: Principal = Depends(_require_direct_owner),
    store: ExperienceStore = Depends(get_experience_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        saved, created = await store.record_lesson(
            domain=req.domain,
            cue=req.cue,
            lesson=req.lesson,
            evidence=req.evidence,
            source=req.source,
            status=req.status,
            tool_name=req.tool_name,
            approved_by=owner.user_id if req.status == "active" else "",
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    rec = await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="experience_lesson_create",
        risk_tier="medium",
        outcome="executed",
        args_obj={
            "domain": saved["domain"],
            "cue": saved["cue"],
            "source": saved["source"],
            "status": saved["status"],
        },
        result_obj={
            "lesson_id": saved["lesson_id"],
            "created": created,
            "status": saved["status"],
            "hit_count": saved["hit_count"],
        },
        metadata={"action": "experience_lesson_create", "lesson_id": saved["lesson_id"]},
    )
    return {
        "lesson": saved,
        "created": created,
        "receipt_seq": int(rec["sequence"]),
    }


@router.put("/{lesson_id}")
async def update_experience_lesson(
    lesson_id: str,
    req: UpdateExperienceLessonRequest,
    owner: Principal = Depends(_require_direct_owner),
    store: ExperienceStore = Depends(get_experience_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        updated = await store.update_lesson(
            lesson_id,
            domain=req.domain,
            cue=req.cue,
            lesson=req.lesson,
            evidence=req.evidence,
            tool_name=req.tool_name,
        )
    except ValueError as exc:
        code = (
            status.HTTP_409_CONFLICT
            if "already exists" in str(exc).lower()
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=str(exc)) from exc

    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Experience lesson '{lesson_id}' not found",
        )

    rec = await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="experience_lesson_update",
        risk_tier="medium",
        outcome="executed",
        args_obj={
            "lesson_id": updated["lesson_id"],
            "domain": updated["domain"],
            "cue": updated["cue"],
        },
        result_obj={
            "lesson_id": updated["lesson_id"],
            "status": updated["status"],
            "updated_at": updated["updated_at"],
        },
        metadata={"action": "experience_lesson_update", "lesson_id": updated["lesson_id"]},
    )
    return {
        "lesson": updated,
        "receipt_seq": int(rec["sequence"]),
    }


@router.post("/{lesson_id}/approve")
async def approve_experience_lesson(
    lesson_id: str,
    req: ExperienceDecisionRequest | None = None,
    owner: Principal = Depends(_require_direct_owner),
    store: ExperienceStore = Depends(get_experience_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    approved = await store.approve_lesson(lesson_id, approved_by=owner.user_id)
    if approved is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Experience lesson '{lesson_id}' not found",
        )
    reason = req.reason.strip() if req is not None else ""
    rec = await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="experience_lesson_approve",
        risk_tier="medium",
        outcome="approved",
        args_obj={"lesson_id": approved["lesson_id"], "reason": reason},
        result_obj={
            "lesson_id": approved["lesson_id"],
            "status": approved["status"],
            "approved_by": approved["approved_by"],
            "approved_at": approved["approved_at"],
        },
        metadata={"action": "experience_lesson_approve", "lesson_id": approved["lesson_id"]},
    )
    return {
        "lesson": approved,
        "receipt_seq": int(rec["sequence"]),
    }


@router.post("/{lesson_id}/reject")
async def reject_experience_lesson(
    lesson_id: str,
    req: ExperienceDecisionRequest | None = None,
    owner: Principal = Depends(_require_direct_owner),
    store: ExperienceStore = Depends(get_experience_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    rejected = await store.reject_lesson(lesson_id)
    if rejected is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Experience lesson '{lesson_id}' not found",
        )
    reason = req.reason.strip() if req is not None else ""
    rec = await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="experience_lesson_reject",
        risk_tier="medium",
        outcome="rejected",
        args_obj={"lesson_id": rejected["lesson_id"], "reason": reason},
        result_obj={
            "lesson_id": rejected["lesson_id"],
            "status": rejected["status"],
            "updated_at": rejected["updated_at"],
        },
        metadata={"action": "experience_lesson_reject", "lesson_id": rejected["lesson_id"]},
    )
    return {
        "lesson": rejected,
        "receipt_seq": int(rec["sequence"]),
    }


@router.delete("/{lesson_id}")
async def delete_experience_lesson(
    lesson_id: str,
    owner: Principal = Depends(_require_direct_owner),
    store: ExperienceStore = Depends(get_experience_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    deleted = await store.delete_lesson(lesson_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Experience lesson '{lesson_id}' not found",
        )
    rec = await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="experience_lesson_delete",
        risk_tier="medium",
        outcome="executed",
        args_obj={"lesson_id": lesson_id},
        result_obj={"lesson_id": lesson_id, "deleted": True},
        metadata={"action": "experience_lesson_delete", "lesson_id": lesson_id},
    )
    return {
        "deleted": True,
        "lesson_id": lesson_id,
        "receipt_seq": int(rec["sequence"]),
    }

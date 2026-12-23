from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import (
    get_harness_optimizer,
    get_receipt_ledger,
    get_routine_scheduler,
    get_routine_store,
    require_owner,
)
from app.experience.optimizer import (
    HarnessOptimizer,
    OptimizerBusyError,
    ProposalStateError,
    SecurityInvariantViolationError,
)
from app.experience.optimizer_store import (
    MAX_OPTIMIZER_TIMEOUT_SECONDS,
    MIN_OPTIMIZER_TIMEOUT_SECONDS,
)
from app.scheduler.runner import RoutineScheduler
from app.scheduler.store import RoutineStore, ScheduledRoutine
from app.security.access_policy import OWNER_USER_ID, Principal
from app.security.receipts import ReceiptLedger
from app.voice_station.shared_room import SHARED_ROOM_USER_ID

router = APIRouter(prefix="/api/v1/owner/harness", tags=["harness-optimizer"])

_HARNESS_ROUTINE_NAME = "Harness Optimizer (Overnight)"


def _require_direct_owner(owner: Principal = Depends(require_owner)) -> Principal:
    if not (
        owner.is_owner
        and owner.user_id != SHARED_ROOM_USER_ID
        and owner.impersonated_by is None
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct Owner privilege required for Harness Optimizer",
        )
    return owner


class HarnessScheduleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    cron_expr: str | None = Field(default=None, min_length=5, max_length=128)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    mode: Literal["dry_run_mock", "live"] | None = None
    timeout_seconds: int | None = Field(
        default=None,
        ge=MIN_OPTIMIZER_TIMEOUT_SECONDS,
        le=MAX_OPTIMIZER_TIMEOUT_SECONDS,
    )


class HarnessRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["dry_run_mock", "live"] = "dry_run_mock"


class HarnessDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=500)


class CreateRegressionCaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    domain: str = Field(default="general", min_length=1, max_length=48)
    user_message: str = Field(min_length=1, max_length=600)
    expected_tool: str = Field(default="", max_length=80)
    must_include: str = Field(default="", max_length=240)
    must_not_include: str = Field(default="", max_length=240)
    enabled: bool = True


async def _find_harness_routine(routine_store: RoutineStore) -> ScheduledRoutine | None:
    routines = await routine_store.list_routines(
        user_id=OWNER_USER_ID,
        kind="harness_optimizer",
    )
    return routines[0] if routines else None


@router.get("/status")
async def get_harness_status(
    _owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
    routine_store: RoutineStore = Depends(get_routine_store),
) -> dict[str, Any]:
    config = await optimizer.store.get_config()
    proposal_counts = await optimizer.store.count_proposals_by_status()
    cases = await optimizer.store.list_regression_cases()
    routine = await _find_harness_routine(routine_store)
    return {
        "surface_files": optimizer.get_surface_files_status(),
        "config": config,
        "running": optimizer.is_running,
        "proposal_counts": proposal_counts,
        "regression_case_count": len(cases),
        "routine": routine.to_dict() if routine is not None else None,
    }


@router.put("/schedule")
async def update_harness_schedule(
    req: HarnessScheduleUpdateRequest,
    owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
    routine_store: RoutineStore = Depends(get_routine_store),
    scheduler: RoutineScheduler = Depends(get_routine_scheduler),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        config = await optimizer.store.update_config(
            enabled=req.enabled,
            cron_expr=req.cron_expr,
            timezone_name=req.timezone,
            mode=req.mode,
            timeout_seconds=req.timeout_seconds,
            updated_by=owner.user_id,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    now_utc = scheduler.now_utc()
    existing_routine = await _find_harness_routine(routine_store)
    target_status = "active" if config["enabled"] else "paused"
    if existing_routine is None:
        routine = await routine_store.create_routine(
            user_id=OWNER_USER_ID,
            name=_HARNESS_ROUTINE_NAME,
            kind="harness_optimizer",
            prompt="",
            schedule_type="cron",
            schedule_value=config["cron_expr"],
            timezone_name=config["timezone"],
            status=target_status,
            metadata={
                "mode": config["mode"],
                "timeout_seconds": config["timeout_seconds"],
            },
            now=now_utc,
        )
    else:
        routine = await routine_store.update_routine(
            existing_routine.id,
            schedule_type="cron",
            schedule_value=config["cron_expr"],
            timezone_name=config["timezone"],
            status=target_status,
            metadata={
                "mode": config["mode"],
                "timeout_seconds": config["timeout_seconds"],
            },
            now=now_utc,
        )

    rec = await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="harness_schedule_update",
        risk_tier="medium",
        outcome="executed",
        args_obj={
            "enabled": config["enabled"],
            "cron_expr": config["cron_expr"],
            "timezone": config["timezone"],
            "mode": config["mode"],
            "timeout_seconds": config["timeout_seconds"],
        },
        result_obj={
            "routine_id": routine.id,
            "routine_status": routine.status,
            "next_run_at": routine.next_run_at,
        },
        metadata={"action": "harness_schedule_update", "routine_id": routine.id},
    )
    return {
        "config": config,
        "routine": routine.to_dict(),
        "receipt_seq": int(rec["sequence"]),
    }


@router.post("/run", status_code=status.HTTP_201_CREATED)
async def run_harness_optimizer(
    req: HarnessRunRequest | None = None,
    _owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
) -> dict[str, Any]:
    mode = req.mode if req is not None else "dry_run_mock"
    try:
        proposal = await optimizer.run_optimization(mode=mode, trigger="manual")
    except OptimizerBusyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return {"proposal": proposal}


@router.get("/proposals")
async def list_harness_proposals(
    status_filter: Literal["pending_review", "applied", "rejected", "rolled_back"] | None = Query(
        default=None, alias="status"
    ),
    limit: int = Query(default=50, ge=1, le=200),
    _owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
) -> dict[str, Any]:
    proposals = await optimizer.store.list_proposals(status=status_filter, limit=limit)
    counts = await optimizer.store.count_proposals_by_status()
    return {
        "proposals": proposals,
        "counts": counts,
    }


@router.get("/proposals/{proposal_id}")
async def get_harness_proposal(
    proposal_id: str,
    _owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
) -> dict[str, Any]:
    proposal = await optimizer.store.get_proposal(proposal_id)
    if proposal is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Harness Proposal '{proposal_id}' not found",
        )
    return {"proposal": proposal}


@router.post("/proposals/{proposal_id}/approve")
async def approve_harness_proposal(
    proposal_id: str,
    req: HarnessDecisionRequest | None = None,
    owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
) -> dict[str, Any]:
    reason = req.reason.strip() if req is not None else ""
    try:
        proposal, receipt = await optimizer.approve_and_apply(
            proposal_id,
            actor_user_id=owner.user_id,
            reason=reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProposalStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (SecurityInvariantViolationError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {
        "proposal": proposal,
        "receipt_seq": int(receipt["sequence"]),
    }


@router.post("/proposals/{proposal_id}/reject")
async def reject_harness_proposal(
    proposal_id: str,
    req: HarnessDecisionRequest | None = None,
    owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
) -> dict[str, Any]:
    reason = req.reason.strip() if req is not None else ""
    try:
        proposal, receipt = await optimizer.reject_proposal(
            proposal_id,
            actor_user_id=owner.user_id,
            reason=reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProposalStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return {
        "proposal": proposal,
        "receipt_seq": int(receipt["sequence"]),
    }


@router.post("/proposals/{proposal_id}/rollback")
async def rollback_harness_proposal(
    proposal_id: str,
    req: HarnessDecisionRequest | None = None,
    owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
) -> dict[str, Any]:
    reason = req.reason.strip() if req is not None else ""
    try:
        proposal, receipt = await optimizer.rollback_proposal(
            proposal_id,
            actor_user_id=owner.user_id,
            reason=reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProposalStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {
        "proposal": proposal,
        "receipt_seq": int(receipt["sequence"]),
    }


@router.get("/regression-cases")
async def list_regression_cases(
    _owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
) -> dict[str, Any]:
    cases = await optimizer.store.list_regression_cases()
    return {"cases": cases, "count": len(cases)}


@router.post("/regression-cases", status_code=status.HTTP_201_CREATED)
async def create_regression_case(
    req: CreateRegressionCaseRequest,
    owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
) -> dict[str, Any]:
    try:
        case = await optimizer.store.create_regression_case(
            name=req.name,
            domain=req.domain,
            user_message=req.user_message,
            expected_tool=req.expected_tool,
            must_include=req.must_include,
            must_not_include=req.must_not_include,
            enabled=req.enabled,
            created_by=owner.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"case": case}


@router.delete("/regression-cases/{case_id}")
async def delete_regression_case(
    case_id: str,
    _owner: Principal = Depends(_require_direct_owner),
    optimizer: HarnessOptimizer = Depends(get_harness_optimizer),
) -> dict[str, Any]:
    deleted = await optimizer.store.delete_regression_case(case_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Harness regression case '{case_id}' not found",
        )
    return {"deleted": True, "case_id": case_id}

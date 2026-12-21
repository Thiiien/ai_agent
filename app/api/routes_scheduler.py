from __future__ import annotations

import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import (
    get_morning_digest_composer,
    get_receipt_ledger,
    get_routine_scheduler,
    get_routine_store,
    get_voice_station_hub,
    require_owner,
)
from app.scheduler.cron import DEFAULT_TIMEZONE
from app.scheduler.digest import (
    DEFAULT_NEWS_QUERY,
    MAX_NEWS_ITEMS,
    MAX_NEWS_QUERY_CHARS,
    MorningDigestComposer,
)
from app.scheduler.runner import RoutineScheduler
from app.scheduler.store import RoutineRunLog, RoutineStore, ScheduledRoutine
from app.security.access_policy import OWNER_USER_ID, Principal
from app.security.receipts import ReceiptLedger
from app.voice_station.store import VoiceStationHub, validate_station_id

router = APIRouter(prefix="/api/v1/owner", tags=["scheduler"])

DEFAULT_MORNING_DIGEST_NAME = "Morning Digest"
DEFAULT_MORNING_DIGEST_TIME = "07:00"
DEFAULT_MORNING_DIGEST_CRON = "0 7 * * *"
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def _daily_time_to_cron(raw_time: str) -> tuple[str, str]:
    text = str(raw_time or "").strip()
    match = _HHMM_RE.match(text)
    if not match:
        raise ValueError(f"Invalid daily_time '{raw_time}': expected HH:MM (00:00..23:59)")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        raise ValueError(f"Invalid daily_time '{raw_time}': expected HH:MM (00:00..23:59)")
    return f"{hour:02d}:{minute:02d}", f"{minute} {hour} * * *"


def _cron_to_daily_time(schedule_type: str, schedule_value: str) -> str:
    if schedule_type != "cron":
        return ""
    parts = str(schedule_value or "").strip().split()
    if len(parts) != 5 or parts[2:] != ["*", "*", "*"]:
        return ""
    if not (parts[0].isdigit() and parts[1].isdigit()):
        return ""
    minute, hour = int(parts[0]), int(parts[1])
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return f"{hour:02d}:{minute:02d}"
    return ""


def _validate_routine_metadata(raw: dict[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        return {}
    cleaned = dict(raw)
    if "include_news" in cleaned:
        cleaned["include_news"] = bool(cleaned["include_news"])
    if "news_query" in cleaned:
        q = " ".join(str(cleaned["news_query"] or "").split()).strip()
        if len(q) > MAX_NEWS_QUERY_CHARS:
            raise ValueError(f"news_query must be at most {MAX_NEWS_QUERY_CHARS} characters")
        cleaned["news_query"] = q
    if "max_news_items" in cleaned:
        val = cleaned["max_news_items"]
        if isinstance(val, bool) or not isinstance(val, int) or val < 1 or val > MAX_NEWS_ITEMS:
            raise ValueError(f"max_news_items must be an integer between 1 and {MAX_NEWS_ITEMS}")
    return cleaned


def _serialize_morning_digest(
    routine: ScheduledRoutine | None,
    latest_run: RoutineRunLog | None,
) -> dict[str, Any]:
    if routine is None:
        return {
            "configured": False,
            "routine_id": None,
            "name": DEFAULT_MORNING_DIGEST_NAME,
            "enabled": False,
            "status": "paused",
            "daily_time": DEFAULT_MORNING_DIGEST_TIME,
            "schedule_type": "cron",
            "schedule_value": DEFAULT_MORNING_DIGEST_CRON,
            "timezone": DEFAULT_TIMEZONE,
            "station_id": "",
            "allow_personal_spoken_digest": False,
            "include_news": False,
            "news_query": DEFAULT_NEWS_QUERY,
            "next_run_at": "",
            "last_run_at": "",
            "latest_run": None,
        }
    meta = routine.metadata if isinstance(routine.metadata, dict) else {}
    return {
        "configured": True,
        "routine_id": routine.id,
        "name": routine.name,
        "enabled": routine.status == "active",
        "status": routine.status,
        "daily_time": _cron_to_daily_time(routine.schedule_type, routine.schedule_value),
        "schedule_type": routine.schedule_type,
        "schedule_value": routine.schedule_value,
        "timezone": routine.timezone,
        "station_id": routine.station_id,
        "allow_personal_spoken_digest": routine.allow_personal_spoken_digest,
        "include_news": bool(meta.get("include_news", False)),
        "news_query": str(meta.get("news_query") or ""),
        "next_run_at": routine.next_run_at,
        "last_run_at": routine.last_run_at,
        "latest_run": latest_run.to_dict() if latest_run is not None else None,
    }


async def _find_owner_morning_digest(routine_store: RoutineStore) -> ScheduledRoutine | None:
    routines = await routine_store.list_routines(user_id=OWNER_USER_ID, kind="morning_digest")
    return routines[0] if routines else None


class OwnerCreateRoutineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(default=OWNER_USER_ID, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["prompt", "morning_digest"] = "prompt"
    prompt: str = Field(default="", max_length=4000)
    schedule_type: Literal["cron", "interval", "once"]
    schedule_value: str = Field(min_length=1, max_length=128)
    timezone: str = Field(default=DEFAULT_TIMEZONE, min_length=1, max_length=64)
    status: Literal["active", "paused"] = "active"
    station_id: str = Field(default="", max_length=64)
    allow_personal_spoken_digest: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class OwnerUpdateRoutineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    kind: Literal["prompt", "morning_digest"] | None = None
    prompt: str | None = Field(default=None, max_length=4000)
    schedule_type: Literal["cron", "interval", "once"] | None = None
    schedule_value: str | None = Field(default=None, min_length=1, max_length=128)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    status: Literal["active", "paused"] | None = None
    station_id: str | None = Field(default=None, max_length=64)
    allow_personal_spoken_digest: bool | None = None
    metadata: dict[str, Any] | None = None


class OwnerRunRoutineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force_speak: bool = True


class OwnerMorningDigestUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None
    daily_time: str | None = Field(default=None, max_length=16)
    schedule_value: str | None = Field(default=None, max_length=128)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    station_id: str | None = Field(default=None, max_length=64)
    allow_personal_spoken_digest: bool | None = None
    include_news: bool | None = None
    news_query: str | None = Field(default=None, max_length=MAX_NEWS_QUERY_CHARS)
    max_news_items: int | None = Field(default=None, ge=1, le=MAX_NEWS_ITEMS)


class OwnerMorningDigestRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    speak: bool = True
    station_id: str | None = Field(default=None, max_length=64)
    allow_personal_spoken_digest: bool | None = None
    include_news: bool | None = None
    news_query: str | None = Field(default=None, max_length=MAX_NEWS_QUERY_CHARS)


@router.get("/routines")
async def list_owner_routines(
    user_id: str | None = Query(default=None, max_length=64),
    kind: str | None = Query(default=None, max_length=32),
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
    _owner: Principal = Depends(require_owner),
    routine_store: RoutineStore = Depends(get_routine_store),
) -> dict[str, Any]:
    try:
        routines = await routine_store.list_routines(
            user_id=user_id,
            kind=kind,
            status=status_filter,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    items: list[dict[str, Any]] = []
    for routine in routines:
        latest = await routine_store.get_latest_run_log(routine.id)
        item = routine.to_dict()
        item["latest_run"] = latest.to_dict() if latest is not None else None
        items.append(item)
    return {"routines": items, "count": len(items)}


@router.post("/routines", status_code=status.HTTP_201_CREATED)
async def create_owner_routine(
    req: OwnerCreateRoutineRequest,
    owner: Principal = Depends(require_owner),
    routine_store: RoutineStore = Depends(get_routine_store),
    scheduler: RoutineScheduler = Depends(get_routine_scheduler),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        clean_meta = _validate_routine_metadata(req.metadata)
        routine = await routine_store.create_routine(
            user_id=req.user_id,
            name=req.name,
            kind=req.kind,
            prompt=req.prompt,
            schedule_type=req.schedule_type,
            schedule_value=req.schedule_value,
            timezone_name=req.timezone,
            status=req.status,
            station_id=req.station_id,
            allow_personal_spoken_digest=req.allow_personal_spoken_digest,
            metadata=clean_meta,
            now=scheduler.now_utc(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="create_scheduled_routine",
        risk_tier="medium",
        outcome="executed",
        args_obj=req.model_dump(),
        result_obj=routine.to_dict(),
        metadata={"routine_id": routine.id, "target_user_id": routine.user_id},
    )
    return {"routine": routine.to_dict()}


@router.patch("/routines/{routine_id}")
async def update_owner_routine(
    routine_id: str,
    req: OwnerUpdateRoutineRequest,
    owner: Principal = Depends(require_owner),
    routine_store: RoutineStore = Depends(get_routine_store),
    scheduler: RoutineScheduler = Depends(get_routine_scheduler),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    fields = req.model_fields_set
    kwargs: dict[str, Any] = {"now": scheduler.now_utc()}
    if "name" in fields and req.name is not None:
        kwargs["name"] = req.name
    if "kind" in fields and req.kind is not None:
        kwargs["kind"] = req.kind
    if "prompt" in fields and req.prompt is not None:
        kwargs["prompt"] = req.prompt
    if "schedule_type" in fields and req.schedule_type is not None:
        kwargs["schedule_type"] = req.schedule_type
    if "schedule_value" in fields and req.schedule_value is not None:
        kwargs["schedule_value"] = req.schedule_value
    if "timezone" in fields and req.timezone is not None:
        kwargs["timezone_name"] = req.timezone
    if "status" in fields and req.status is not None:
        kwargs["status"] = req.status
    if "station_id" in fields and req.station_id is not None:
        kwargs["station_id"] = req.station_id
    if "allow_personal_spoken_digest" in fields and req.allow_personal_spoken_digest is not None:
        kwargs["allow_personal_spoken_digest"] = req.allow_personal_spoken_digest
    if "metadata" in fields and req.metadata is not None:
        try:
            kwargs["metadata"] = _validate_routine_metadata(req.metadata)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        updated = await routine_store.update_routine(routine_id, **kwargs)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="update_scheduled_routine",
        risk_tier="medium",
        outcome="executed",
        args_obj={"routine_id": routine_id, **req.model_dump(exclude_unset=True)},
        result_obj=updated.to_dict(),
        metadata={"routine_id": updated.id, "target_user_id": updated.user_id},
    )
    return {"routine": updated.to_dict()}


@router.delete("/routines/{routine_id}")
async def delete_owner_routine(
    routine_id: str,
    owner: Principal = Depends(require_owner),
    routine_store: RoutineStore = Depends(get_routine_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    existing = await routine_store.get_routine(routine_id)
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Scheduled Routine '{routine_id}' not found",
        )
    deleted = await routine_store.delete_routine(routine_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Scheduled Routine '{routine_id}' not found",
        )

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="delete_scheduled_routine",
        risk_tier="high",
        outcome="executed",
        args_obj={"routine_id": routine_id},
        result_obj={"deleted": True, "name": existing.name, "user_id": existing.user_id},
        metadata={"routine_id": routine_id, "target_user_id": existing.user_id},
    )
    return {"status": "deleted", "routine_id": routine_id}


@router.get("/routines/{routine_id}/logs")
async def list_owner_routine_logs(
    routine_id: str,
    limit: int = Query(default=30, ge=1, le=200),
    _owner: Principal = Depends(require_owner),
    routine_store: RoutineStore = Depends(get_routine_store),
) -> dict[str, Any]:
    existing = await routine_store.get_routine(routine_id)
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Scheduled Routine '{routine_id}' not found",
        )
    logs = await routine_store.list_run_logs(routine_id=routine_id, limit=limit)
    return {
        "routine_id": routine_id,
        "logs": [log.to_dict() for log in logs],
    }


@router.post("/routines/{routine_id}/run")
async def run_owner_routine_now(
    routine_id: str,
    req: OwnerRunRoutineRequest | None = None,
    owner: Principal = Depends(require_owner),
    routine_store: RoutineStore = Depends(get_routine_store),
    scheduler: RoutineScheduler = Depends(get_routine_scheduler),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    body = req or OwnerRunRoutineRequest()
    try:
        run_log = await scheduler.run_routine_now(
            routine_id,
            trigger="manual",
            force_speak=body.force_speak,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    refreshed = await routine_store.get_routine(routine_id)
    playback_queued = bool(run_log.spoken_text and refreshed is not None and refreshed.station_id)
    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="run_scheduled_routine_now",
        risk_tier="low",
        outcome="executed",
        args_obj={"routine_id": routine_id, "force_speak": body.force_speak},
        result_obj={
            "run_log_id": run_log.id,
            "status": run_log.status,
            "playback_queued": playback_queued,
        },
        metadata={"routine_id": routine_id, "run_log_id": run_log.id},
    )
    return {
        "routine": refreshed.to_dict() if refreshed is not None else None,
        "run_log": run_log.to_dict(),
        "playback_queued": playback_queued,
    }


@router.get("/morning-digest")
async def get_owner_morning_digest(
    _owner: Principal = Depends(require_owner),
    routine_store: RoutineStore = Depends(get_routine_store),
) -> dict[str, Any]:
    routine = await _find_owner_morning_digest(routine_store)
    latest = await routine_store.get_latest_run_log(routine.id) if routine is not None else None
    return _serialize_morning_digest(routine, latest)


@router.put("/morning-digest")
async def upsert_owner_morning_digest(
    req: OwnerMorningDigestUpsertRequest,
    owner: Principal = Depends(require_owner),
    routine_store: RoutineStore = Depends(get_routine_store),
    scheduler: RoutineScheduler = Depends(get_routine_scheduler),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    existing = await _find_owner_morning_digest(routine_store)
    fields = req.model_fields_set

    try:
        if "schedule_value" in fields and req.schedule_value and req.schedule_value.strip():
            cron_expr = req.schedule_value.strip()
        elif "daily_time" in fields and req.daily_time is not None:
            _, cron_expr = _daily_time_to_cron(req.daily_time)
        elif existing is not None:
            cron_expr = existing.schedule_value
        else:
            cron_expr = DEFAULT_MORNING_DIGEST_CRON

        meta = dict(existing.metadata) if existing is not None else {}
        if "include_news" in fields and req.include_news is not None:
            meta["include_news"] = bool(req.include_news)
        if "news_query" in fields and req.news_query is not None:
            meta["news_query"] = req.news_query
        if "max_news_items" in fields and req.max_news_items is not None:
            meta["max_news_items"] = req.max_news_items
        clean_meta = _validate_routine_metadata(meta)

        now_utc = scheduler.now_utc()
        if existing is None:
            routine = await routine_store.create_routine(
                user_id=OWNER_USER_ID,
                name=(req.name or DEFAULT_MORNING_DIGEST_NAME),
                kind="morning_digest",
                prompt="",
                schedule_type="cron",
                schedule_value=cron_expr,
                timezone_name=(req.timezone or DEFAULT_TIMEZONE),
                status="active" if (req.enabled if req.enabled is not None else True) else "paused",
                station_id=req.station_id or "",
                allow_personal_spoken_digest=bool(req.allow_personal_spoken_digest or False),
                metadata=clean_meta,
                now=now_utc,
            )
        else:
            update_kwargs: dict[str, Any] = {
                "schedule_type": "cron",
                "schedule_value": cron_expr,
                "metadata": clean_meta,
                "now": now_utc,
            }
            if "name" in fields and req.name is not None:
                update_kwargs["name"] = req.name
            if "enabled" in fields and req.enabled is not None:
                update_kwargs["status"] = "active" if req.enabled else "paused"
            if "timezone" in fields and req.timezone is not None:
                update_kwargs["timezone_name"] = req.timezone
            if "station_id" in fields and req.station_id is not None:
                update_kwargs["station_id"] = req.station_id
            if (
                "allow_personal_spoken_digest" in fields
                and req.allow_personal_spoken_digest is not None
            ):
                update_kwargs["allow_personal_spoken_digest"] = req.allow_personal_spoken_digest
            routine = await routine_store.update_routine(existing.id, **update_kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    latest = await routine_store.get_latest_run_log(routine.id)
    serialized = _serialize_morning_digest(routine, latest)
    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="upsert_morning_digest",
        risk_tier="medium",
        outcome="executed",
        args_obj=req.model_dump(exclude_unset=True),
        result_obj={
            "routine_id": routine.id,
            "status": routine.status,
            "schedule_value": routine.schedule_value,
            "timezone": routine.timezone,
            "station_id": routine.station_id,
            "allow_personal_spoken_digest": routine.allow_personal_spoken_digest,
            "include_news": serialized["include_news"],
        },
        metadata={"routine_id": routine.id},
    )
    return serialized


@router.post("/morning-digest/run")
async def run_owner_morning_digest_now(
    req: OwnerMorningDigestRunRequest | None = None,
    owner: Principal = Depends(require_owner),
    routine_store: RoutineStore = Depends(get_routine_store),
    scheduler: RoutineScheduler = Depends(get_routine_scheduler),
    composer: MorningDigestComposer = Depends(get_morning_digest_composer),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    body = req or OwnerMorningDigestRunRequest()
    try:
        station_override = (
            validate_station_id(body.station_id)
            if body.station_id is not None and body.station_id.strip()
            else ""
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    saved = await _find_owner_morning_digest(routine_store)
    has_content_override = (
        body.allow_personal_spoken_digest is not None
        or body.include_news is not None
        or body.news_query is not None
    )

    run_log: RoutineRunLog | None = None
    playback_item: dict[str, Any] | None = None
    queued_station_id = ""
    playback_queued = False

    can_run_saved_directly = (
        saved is not None
        and body.speak
        and not has_content_override
        and bool(saved.station_id)
        and (not station_override or station_override == saved.station_id)
    )

    if can_run_saved_directly:
        assert saved is not None
        run_log = await scheduler.run_routine_now(
            saved.id,
            trigger="test",
            force_speak=True,
        )
        full_output = run_log.full_output
        spoken_text = run_log.spoken_text
        playback_queued = bool(run_log.spoken_text)
        queued_station_id = saved.station_id if playback_queued else ""
        privacy_scope = (
            "user_opted_in" if saved.allow_personal_spoken_digest else "shared_room"
        )
        routine_id: str | None = saved.id
    else:
        now_utc = scheduler.now_utc()
        base_meta = dict(saved.metadata) if saved is not None else {}
        if body.include_news is not None:
            base_meta["include_news"] = bool(body.include_news)
        if body.news_query is not None:
            base_meta["news_query"] = body.news_query
        try:
            clean_meta = _validate_routine_metadata(base_meta)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        effective_routine = ScheduledRoutine(
            id=saved.id if saved is not None else "rt_morning_digest_preview",
            user_id=OWNER_USER_ID,
            name=saved.name if saved is not None else DEFAULT_MORNING_DIGEST_NAME,
            kind="morning_digest",
            prompt="",
            schedule_type=saved.schedule_type if saved is not None else "cron",
            schedule_value=saved.schedule_value if saved is not None else DEFAULT_MORNING_DIGEST_CRON,
            timezone=saved.timezone if saved is not None else DEFAULT_TIMEZONE,
            status=saved.status if saved is not None else "active",
            next_run_at=saved.next_run_at if saved is not None else "",
            last_run_at=saved.last_run_at if saved is not None else "",
            station_id=station_override or (saved.station_id if saved is not None else ""),
            allow_personal_spoken_digest=(
                body.allow_personal_spoken_digest
                if body.allow_personal_spoken_digest is not None
                else (saved.allow_personal_spoken_digest if saved is not None else False)
            ),
            metadata=clean_meta,
        )
        composed = await composer.compose(effective_routine, owner, now=now_utc)
        full_output = composed.full_output
        spoken_text = composed.spoken_text
        privacy_scope = composed.privacy_scope
        routine_id = saved.id if saved is not None else None

        if body.speak and composed.spoken_text:
            target_station = station_override or (saved.station_id if saved is not None else "") or None
            playback_item = hub.enqueue_playback(
                target_station,
                composed.spoken_text,
                kind="proactive_announcement",
                privacy_scope=composed.privacy_scope,
                metadata={
                    "routine_id": routine_id,
                    "routine_kind": "morning_digest",
                    "trigger": "test",
                    "target_user_id": owner.user_id,
                },
            )
            playback_queued = True
            queued_station_id = str(playback_item["station_id"])

        if saved is not None:
            await routine_store.record_execution_result(saved.id, last_run_at=now_utc)
            run_log = await routine_store.append_run_log(
                routine_id=saved.id,
                user_id=saved.user_id,
                trigger="test",
                started_at=now_utc,
                finished_at=now_utc,
                status="completed",
                output_preview=composed.spoken_text or composed.full_output,
                full_output=composed.full_output,
                spoken_text=composed.spoken_text if playback_queued else "",
            )

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="run_morning_digest_now",
        risk_tier="low",
        outcome="executed",
        args_obj=body.model_dump(),
        result_obj={
            "routine_id": routine_id,
            "run_log_id": run_log.id if run_log is not None else None,
            "privacy_scope": privacy_scope,
            "playback_queued": playback_queued,
            "station_id": queued_station_id,
        },
        metadata={
            "routine_id": routine_id,
            "run_log_id": run_log.id if run_log is not None else None,
            "station_id": queued_station_id or None,
            "privacy_scope": privacy_scope,
        },
    )
    return {
        "status": "completed",
        "routine_id": routine_id,
        "run_log_id": run_log.id if run_log is not None else None,
        "full_output": full_output,
        "spoken_text": spoken_text,
        "privacy_scope": privacy_scope,
        "playback_queued": playback_queued,
        "station_id": queued_station_id,
        "playback_item": playback_item,
    }

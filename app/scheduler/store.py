from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from app.core.config import validate_user_id
from app.memory.db import connect_db, init_db, run_db
from app.scheduler.cron import (
    DEFAULT_TIMEZONE,
    ScheduleType,
    compute_next_run,
    format_utc_iso,
    validate_schedule,
)
from app.security.access_policy import OWNER_USER_ID, Principal
from app.voice_station.store import validate_station_id

RoutineKind = Literal["prompt", "morning_digest", "harness_optimizer"]
RoutineStatus = Literal["active", "paused", "completed"]
RunTrigger = Literal["scheduled", "manual", "test"]
RunStatus = Literal["completed", "blocked_approval", "suppressed_quiet_hours", "error"]

VALID_ROUTINE_KINDS: frozenset[str] = frozenset({"prompt", "morning_digest", "harness_optimizer"})
VALID_ROUTINE_STATUSES: frozenset[str] = frozenset({"active", "paused", "completed"})
VALID_RUN_TRIGGERS: frozenset[str] = frozenset({"scheduled", "manual", "test"})
VALID_RUN_STATUSES: frozenset[str] = frozenset(
    {"completed", "blocked_approval", "suppressed_quiet_hours", "error"}
)

MAX_ROUTINE_NAME_CHARS = 120
MAX_ROUTINE_PROMPT_CHARS = 4000
MAX_OUTPUT_PREVIEW_CHARS = 240
MAX_FULL_OUTPUT_CHARS = 16000

_UNSET = object()


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _clean_name(raw: str) -> str:
    cleaned = " ".join(str(raw or "").split()).strip()
    if not cleaned:
        raise ValueError("Routine name must not be empty")
    if len(cleaned) > MAX_ROUTINE_NAME_CHARS:
        raise ValueError(f"Routine name must be at most {MAX_ROUTINE_NAME_CHARS} characters")
    return cleaned


def _clean_kind(raw: str) -> RoutineKind:
    cleaned = str(raw or "prompt").strip().lower()
    if cleaned not in VALID_ROUTINE_KINDS:
        allowed = ", ".join(sorted(VALID_ROUTINE_KINDS))
        raise ValueError(f"Invalid routine kind '{raw}': expected one of {allowed}")
    return cleaned  # type: ignore[return-value]


def _clean_status(raw: str) -> RoutineStatus:
    cleaned = str(raw or "active").strip().lower()
    if cleaned not in VALID_ROUTINE_STATUSES:
        allowed = ", ".join(sorted(VALID_ROUTINE_STATUSES))
        raise ValueError(f"Invalid routine status '{raw}': expected one of {allowed}")
    return cleaned  # type: ignore[return-value]


def _clean_prompt(raw: str, kind: RoutineKind) -> str:
    cleaned = str(raw or "").strip()
    if kind == "prompt" and not cleaned:
        raise ValueError("Prompt routine requires a non-empty prompt")
    if len(cleaned) > MAX_ROUTINE_PROMPT_CHARS:
        raise ValueError(f"Routine prompt must be at most {MAX_ROUTINE_PROMPT_CHARS} characters")
    return cleaned


def _clean_station_id(raw: str) -> str:
    cleaned = str(raw or "").strip()
    if not cleaned:
        return ""
    return validate_station_id(cleaned)


def _clean_metadata(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("metadata must be a JSON object")
    # Verify JSON-serializable at trust boundary
    return json.loads(json.dumps(dict(raw), ensure_ascii=False))


@dataclass(frozen=True, slots=True)
class ScheduledRoutine:
    id: str
    user_id: str
    name: str
    kind: RoutineKind
    prompt: str
    schedule_type: ScheduleType
    schedule_value: str
    timezone: str
    status: RoutineStatus
    next_run_at: str
    last_run_at: str
    station_id: str
    allow_personal_spoken_digest: bool
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "name": self.name,
            "kind": self.kind,
            "prompt": self.prompt,
            "schedule_type": self.schedule_type,
            "schedule_value": self.schedule_value,
            "timezone": self.timezone,
            "status": self.status,
            "next_run_at": self.next_run_at,
            "last_run_at": self.last_run_at,
            "station_id": self.station_id,
            "allow_personal_spoken_digest": self.allow_personal_spoken_digest,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True, slots=True)
class RoutineRunLog:
    id: str
    routine_id: str
    user_id: str
    trigger: RunTrigger
    started_at: str
    finished_at: str
    status: RunStatus
    output_preview: str
    full_output: str
    spoken_text: str
    error: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "routine_id": self.routine_id,
            "user_id": self.user_id,
            "trigger": self.trigger,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "status": self.status,
            "output_preview": self.output_preview,
            "full_output": self.full_output,
            "spoken_text": self.spoken_text,
            "error": self.error,
            "created_at": self.created_at,
        }


def _row_to_routine(row: sqlite3.Row) -> ScheduledRoutine:
    raw_meta = json.loads(str(row["metadata_json"] or "{}"))
    return ScheduledRoutine(
        id=str(row["id"]),
        user_id=str(row["user_id"]),
        name=str(row["name"]),
        kind=str(row["kind"]),  # type: ignore[arg-type]
        prompt=str(row["prompt"]),
        schedule_type=str(row["schedule_type"]),  # type: ignore[arg-type]
        schedule_value=str(row["schedule_value"]),
        timezone=str(row["timezone"]),
        status=str(row["status"]),  # type: ignore[arg-type]
        next_run_at=str(row["next_run_at"] or ""),
        last_run_at=str(row["last_run_at"] or ""),
        station_id=str(row["station_id"] or ""),
        allow_personal_spoken_digest=bool(row["allow_personal_spoken_digest"]),
        metadata=raw_meta if isinstance(raw_meta, dict) else {},
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_run_log(row: sqlite3.Row) -> RoutineRunLog:
    return RoutineRunLog(
        id=str(row["id"]),
        routine_id=str(row["routine_id"]),
        user_id=str(row["user_id"]),
        trigger=str(row["trigger"]),  # type: ignore[arg-type]
        started_at=str(row["started_at"]),
        finished_at=str(row["finished_at"] or ""),
        status=str(row["status"]),  # type: ignore[arg-type]
        output_preview=str(row["output_preview"] or ""),
        full_output=str(row["full_output"] or ""),
        spoken_text=str(row["spoken_text"] or ""),
        error=str(row["error"] or ""),
        created_at=str(row["created_at"]),
    )


def _ensure_authorized_routine(routine: ScheduledRoutine, user: Principal | None) -> None:
    if user is not None and not user.is_owner and routine.user_id != user.user_id:
        raise PermissionError(
            f"User '{user.user_id}' cannot access Scheduled Routine '{routine.id}'"
        )


class RoutineStore:
    """SQLite persistence for User-scoped Scheduled Routines and run logs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    async def create_routine(
        self,
        *,
        user_id: str,
        name: str,
        schedule_type: str,
        schedule_value: str,
        kind: str = "prompt",
        prompt: str = "",
        timezone_name: str = DEFAULT_TIMEZONE,
        status: str = "active",
        station_id: str = "",
        allow_personal_spoken_digest: bool = False,
        metadata: Mapping[str, Any] | None = None,
        now: datetime | None = None,
    ) -> ScheduledRoutine:
        clean_uid = validate_user_id(str(user_id or "").strip())
        clean_name = _clean_name(name)
        clean_kind = _clean_kind(kind)
        if clean_kind == "harness_optimizer" and clean_uid != OWNER_USER_ID:
            raise PermissionError("Scheduled Routine kind 'harness_optimizer' is restricted to Owner")
        clean_prompt = _clean_prompt(prompt, clean_kind)
        clean_status = _clean_status(status)
        clean_station = _clean_station_id(station_id)
        clean_meta = _clean_metadata(metadata)
        clean_type, norm_value, clean_tz = validate_schedule(
            schedule_type,
            schedule_value,
            timezone_name,
        )

        now_utc = _utc_now(now)
        now_iso = format_utc_iso(now_utc)
        next_run_iso = (
            format_utc_iso(compute_next_run(clean_type, norm_value, clean_tz, after=now_utc))
            if clean_status == "active"
            else ""
        )
        routine_id = f"rt_{uuid4().hex[:10]}"
        meta_json = json.dumps(clean_meta, ensure_ascii=False)

        def _insert() -> ScheduledRoutine:
            init_db(self.db_path)
            with connect_db(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO scheduled_routines (
                        id, user_id, name, kind, prompt,
                        schedule_type, schedule_value, timezone, status,
                        next_run_at, last_run_at, station_id,
                        allow_personal_spoken_digest, metadata_json,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?)
                    """,
                    (
                        routine_id,
                        clean_uid,
                        clean_name,
                        clean_kind,
                        clean_prompt,
                        clean_type,
                        norm_value,
                        clean_tz,
                        clean_status,
                        next_run_iso,
                        clean_station,
                        1 if allow_personal_spoken_digest else 0,
                        meta_json,
                        now_iso,
                        now_iso,
                    ),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM scheduled_routines WHERE id = ?",
                    (routine_id,),
                ).fetchone()
                assert row is not None
                return _row_to_routine(row)

        return await run_db(_insert)

    async def get_routine(
        self,
        routine_id: str,
        *,
        user: Principal | None = None,
    ) -> ScheduledRoutine | None:
        clean_id = str(routine_id or "").strip()
        if not clean_id:
            return None

        def _get() -> ScheduledRoutine | None:
            if not self.db_path.is_file():
                return None
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM scheduled_routines WHERE id = ?",
                    (clean_id,),
                ).fetchone()
                if row is None:
                    return None
                routine = _row_to_routine(row)
                if user is not None and not user.is_owner and routine.user_id != user.user_id:
                    return None
                return routine

        return await run_db(_get)

    async def list_routines(
        self,
        *,
        user: Principal | None = None,
        user_id: str | None = None,
        status: str | None = None,
        kind: str | None = None,
    ) -> list[ScheduledRoutine]:
        effective_uid: str | None = None
        if user is not None and not user.is_owner:
            effective_uid = user.user_id
        elif user_id is not None and str(user_id).strip():
            effective_uid = validate_user_id(str(user_id).strip())

        clean_status = _clean_status(status) if status else None
        clean_kind = _clean_kind(kind) if kind else None

        def _list() -> list[ScheduledRoutine]:
            if not self.db_path.is_file():
                return []
            clauses: list[str] = []
            params: list[Any] = []
            if effective_uid is not None:
                clauses.append("user_id = ?")
                params.append(effective_uid)
            if clean_status is not None:
                clauses.append("status = ?")
                params.append(clean_status)
            if clean_kind is not None:
                clauses.append("kind = ?")
                params.append(clean_kind)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    f"SELECT * FROM scheduled_routines {where_sql} ORDER BY updated_at DESC, id ASC",
                    tuple(params),
                ).fetchall()
                return [_row_to_routine(r) for r in rows]

        return await run_db(_list)

    async def update_routine(
        self,
        routine_id: str,
        *,
        user: Principal | None = None,
        now: datetime | None = None,
        name: Any = _UNSET,
        kind: Any = _UNSET,
        prompt: Any = _UNSET,
        schedule_type: Any = _UNSET,
        schedule_value: Any = _UNSET,
        timezone_name: Any = _UNSET,
        status: Any = _UNSET,
        station_id: Any = _UNSET,
        allow_personal_spoken_digest: Any = _UNSET,
        metadata: Any = _UNSET,
    ) -> ScheduledRoutine:
        clean_id = str(routine_id or "").strip()

        def _update() -> ScheduledRoutine:
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM scheduled_routines WHERE id = ?",
                    (clean_id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"Scheduled Routine '{clean_id}' not found")
                existing = _row_to_routine(row)
                _ensure_authorized_routine(existing, user)

                new_name = existing.name if name is _UNSET else _clean_name(str(name))
                new_kind = existing.kind if kind is _UNSET else _clean_kind(str(kind))
                if new_kind == "harness_optimizer" and (
                    existing.user_id != OWNER_USER_ID
                    or (user is not None and not user.is_owner)
                ):
                    raise PermissionError(
                        "Scheduled Routine kind 'harness_optimizer' is restricted to Owner"
                    )
                new_prompt = (
                    _clean_prompt(existing.prompt, new_kind)
                    if prompt is _UNSET
                    else _clean_prompt(str(prompt), new_kind)
                )
                raw_sched_type = (
                    existing.schedule_type if schedule_type is _UNSET else str(schedule_type)
                )
                raw_sched_val = (
                    existing.schedule_value if schedule_value is _UNSET else str(schedule_value)
                )
                raw_tz = existing.timezone if timezone_name is _UNSET else str(timezone_name)
                new_type, new_val, new_tz = validate_schedule(raw_sched_type, raw_sched_val, raw_tz)

                new_status = existing.status if status is _UNSET else _clean_status(str(status))
                new_station = (
                    existing.station_id
                    if station_id is _UNSET
                    else _clean_station_id(str(station_id))
                )
                new_allow_spoken = (
                    existing.allow_personal_spoken_digest
                    if allow_personal_spoken_digest is _UNSET
                    else bool(allow_personal_spoken_digest)
                )
                new_meta = existing.metadata if metadata is _UNSET else _clean_metadata(metadata)

                now_utc = _utc_now(now)
                now_iso = format_utc_iso(now_utc)
                schedule_changed = (
                    new_type != existing.schedule_type
                    or new_val != existing.schedule_value
                    or new_tz != existing.timezone
                )
                if new_status != "active":
                    new_next_run = ""
                elif schedule_changed or existing.status != "active" or not existing.next_run_at:
                    new_next_run = format_utc_iso(
                        compute_next_run(new_type, new_val, new_tz, after=now_utc)
                    )
                else:
                    new_next_run = existing.next_run_at

                conn.execute(
                    """
                    UPDATE scheduled_routines
                    SET name = ?, kind = ?, prompt = ?,
                        schedule_type = ?, schedule_value = ?, timezone = ?,
                        status = ?, next_run_at = ?, station_id = ?,
                        allow_personal_spoken_digest = ?, metadata_json = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_name,
                        new_kind,
                        new_prompt,
                        new_type,
                        new_val,
                        new_tz,
                        new_status,
                        new_next_run,
                        new_station,
                        1 if new_allow_spoken else 0,
                        json.dumps(new_meta, ensure_ascii=False),
                        now_iso,
                        clean_id,
                    ),
                )
                conn.commit()
                updated_row = conn.execute(
                    "SELECT * FROM scheduled_routines WHERE id = ?",
                    (clean_id,),
                ).fetchone()
                assert updated_row is not None
                return _row_to_routine(updated_row)

        return await run_db(_update)

    async def set_status(
        self,
        routine_id: str,
        status: RoutineStatus,
        *,
        user: Principal | None = None,
        now: datetime | None = None,
    ) -> ScheduledRoutine:
        return await self.update_routine(routine_id, user=user, status=status, now=now)

    async def delete_routine(
        self,
        routine_id: str,
        *,
        user: Principal | None = None,
    ) -> bool:
        clean_id = str(routine_id or "").strip()
        if not clean_id:
            return False

        def _delete() -> bool:
            if not self.db_path.is_file():
                return False
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM scheduled_routines WHERE id = ?",
                    (clean_id,),
                ).fetchone()
                if row is None:
                    return False
                _ensure_authorized_routine(_row_to_routine(row), user)
                cur = conn.execute("DELETE FROM scheduled_routines WHERE id = ?", (clean_id,))
                conn.commit()
                return cur.rowcount > 0

        return await run_db(_delete)

    async def list_due_routines(
        self,
        *,
        now: datetime | None = None,
        limit: int = 20,
    ) -> list[ScheduledRoutine]:
        cutoff_iso = format_utc_iso(_utc_now(now))
        capped = max(1, min(int(limit), 200))

        def _due() -> list[ScheduledRoutine]:
            if not self.db_path.is_file():
                return []
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT * FROM scheduled_routines
                    WHERE status = 'active' AND next_run_at != '' AND next_run_at <= ?
                    ORDER BY next_run_at ASC, id ASC
                    LIMIT ?
                    """,
                    (cutoff_iso, capped),
                ).fetchall()
                return [_row_to_routine(r) for r in rows]

        return await run_db(_due)

    async def record_execution_result(
        self,
        routine_id: str,
        *,
        last_run_at: datetime,
        next_run_at: datetime | None | object = _UNSET,
        new_status: RoutineStatus | None = None,
    ) -> ScheduledRoutine | None:
        clean_id = str(routine_id or "").strip()
        last_iso = format_utc_iso(last_run_at)

        def _record() -> ScheduledRoutine | None:
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM scheduled_routines WHERE id = ?",
                    (clean_id,),
                ).fetchone()
                if row is None:
                    return None
                existing = _row_to_routine(row)
                final_status = new_status if new_status is not None else existing.status
                if next_run_at is _UNSET:
                    final_next = existing.next_run_at
                elif next_run_at is None:
                    final_next = ""
                else:
                    assert isinstance(next_run_at, datetime)
                    final_next = format_utc_iso(next_run_at)
                conn.execute(
                    """
                    UPDATE scheduled_routines
                    SET last_run_at = ?, next_run_at = ?, status = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (last_iso, final_next, final_status, last_iso, clean_id),
                )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM scheduled_routines WHERE id = ?",
                    (clean_id,),
                ).fetchone()
                return _row_to_routine(updated) if updated is not None else None

        return await run_db(_record)

    async def append_run_log(
        self,
        *,
        routine_id: str,
        user_id: str,
        trigger: RunTrigger,
        started_at: datetime,
        finished_at: datetime,
        status: RunStatus,
        output_preview: str = "",
        full_output: str = "",
        spoken_text: str = "",
        error: str = "",
    ) -> RoutineRunLog:
        if trigger not in VALID_RUN_TRIGGERS:
            raise ValueError(f"Invalid run trigger '{trigger}'")
        if status not in VALID_RUN_STATUSES:
            raise ValueError(f"Invalid run status '{status}'")
        clean_uid = validate_user_id(str(user_id or "").strip())
        log_id = f"rlog_{uuid4().hex[:10]}"
        started_iso = format_utc_iso(started_at)
        finished_iso = format_utc_iso(finished_at)
        clean_full = str(full_output or "")[:MAX_FULL_OUTPUT_CHARS]
        clean_preview = (
            " ".join(str(output_preview or clean_full).split()).strip()[:MAX_OUTPUT_PREVIEW_CHARS]
        )
        clean_spoken = str(spoken_text or "")[:2000]
        clean_err = str(error or "").strip()[:1000]

        def _insert() -> RoutineRunLog:
            with connect_db(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO routine_run_logs (
                        id, routine_id, user_id, trigger,
                        started_at, finished_at, status,
                        output_preview, full_output, spoken_text, error, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        log_id,
                        routine_id,
                        clean_uid,
                        trigger,
                        started_iso,
                        finished_iso,
                        status,
                        clean_preview,
                        clean_full,
                        clean_spoken,
                        clean_err,
                        finished_iso,
                    ),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM routine_run_logs WHERE id = ?",
                    (log_id,),
                ).fetchone()
                assert row is not None
                return _row_to_run_log(row)

        return await run_db(_insert)

    async def list_run_logs(
        self,
        *,
        routine_id: str | None = None,
        user: Principal | None = None,
        limit: int = 50,
    ) -> list[RoutineRunLog]:
        capped = max(1, min(int(limit), 500))

        def _list() -> list[RoutineRunLog]:
            if not self.db_path.is_file():
                return []
            clauses: list[str] = []
            params: list[Any] = []
            if routine_id is not None and str(routine_id).strip():
                clauses.append("routine_id = ?")
                params.append(str(routine_id).strip())
            if user is not None and not user.is_owner:
                clauses.append("user_id = ?")
                params.append(user.user_id)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(capped)
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    f"SELECT * FROM routine_run_logs {where_sql} "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    tuple(params),
                ).fetchall()
                return [_row_to_run_log(r) for r in rows]

        return await run_db(_list)

    async def get_latest_run_log(
        self,
        routine_id: str,
        *,
        user: Principal | None = None,
    ) -> RoutineRunLog | None:
        logs = await self.list_run_logs(routine_id=routine_id, user=user, limit=1)
        return logs[0] if logs else None

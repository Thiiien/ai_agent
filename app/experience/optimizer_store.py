from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from app.experience.store import normalize_domain, scrub_experience_text
from app.memory.db import connect_db, run_db
from app.scheduler.cron import DEFAULT_TIMEZONE, parse_cron_expression, validate_timezone

ProposalStatus = Literal["pending_review", "applied", "rejected", "rolled_back"]
OptimizerMode = Literal["dry_run_mock", "live"]
OptimizerTrigger = Literal["manual", "scheduled"]

VALID_PROPOSAL_STATUSES: frozenset[str] = frozenset(
    {"pending_review", "applied", "rejected", "rolled_back"}
)
VALID_OPTIMIZER_MODES: frozenset[str] = frozenset({"dry_run_mock", "live"})
VALID_OPTIMIZER_TRIGGERS: frozenset[str] = frozenset({"manual", "scheduled"})

DEFAULT_OPTIMIZER_CRON = "0 3 * * *"
DEFAULT_OPTIMIZER_TIMEOUT_SECONDS = 300
MIN_OPTIMIZER_TIMEOUT_SECONDS = 30
MAX_OPTIMIZER_TIMEOUT_SECONDS = 3600

_OPTIMIZER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS harness_regression_cases (
    case_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    domain TEXT NOT NULL DEFAULT 'general',
    user_message TEXT NOT NULL,
    expected_tool TEXT NOT NULL DEFAULT '',
    must_include TEXT NOT NULL DEFAULT '',
    must_not_include TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL DEFAULT 'owner',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_harness_regression_cases_enabled
    ON harness_regression_cases(enabled, updated_at DESC);

CREATE TABLE IF NOT EXISTS harness_proposals (
    proposal_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending_review',
    mode TEXT NOT NULL DEFAULT 'dry_run_mock',
    target_files_json TEXT NOT NULL DEFAULT '[]',
    unified_diff TEXT NOT NULL DEFAULT '',
    proposed_contents_json TEXT NOT NULL DEFAULT '{}',
    backup_contents_json TEXT NOT NULL DEFAULT '{}',
    baseline_score_json TEXT NOT NULL DEFAULT '{}',
    probe_score_json TEXT NOT NULL DEFAULT '{}',
    security_invariants_ok INTEGER NOT NULL DEFAULT 0,
    security_notes TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    lesson_ids_json TEXT NOT NULL DEFAULT '[]',
    trigger TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    reviewed_by TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT NOT NULL DEFAULT '',
    applied_at TEXT NOT NULL DEFAULT '',
    rolled_back_at TEXT NOT NULL DEFAULT '',
    review_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_harness_proposals_status_created
    ON harness_proposals(status, created_at DESC);

CREATE TABLE IF NOT EXISTS harness_optimizer_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 0,
    cron_expr TEXT NOT NULL DEFAULT '0 3 * * *',
    timezone TEXT NOT NULL DEFAULT 'Asia/Ho_Chi_Minh',
    mode TEXT NOT NULL DEFAULT 'dry_run_mock',
    timeout_seconds INTEGER NOT NULL DEFAULT 300,
    last_run_at TEXT NOT NULL DEFAULT '',
    last_status TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _json_loads_safe(raw: str, default: Any) -> Any:
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return default


def _row_to_case(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "case_id": str(row["case_id"]),
        "name": str(row["name"]),
        "domain": str(row["domain"]),
        "user_message": str(row["user_message"]),
        "expected_tool": str(row["expected_tool"]),
        "must_include": str(row["must_include"]),
        "must_not_include": str(row["must_not_include"]),
        "enabled": bool(row["enabled"]),
        "created_by": str(row["created_by"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _row_to_proposal(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "proposal_id": str(row["proposal_id"]),
        "status": str(row["status"]),
        "mode": str(row["mode"]),
        "target_files": _json_loads_safe(str(row["target_files_json"] or "[]"), []),
        "unified_diff": str(row["unified_diff"]),
        "proposed_contents": _json_loads_safe(str(row["proposed_contents_json"] or "{}"), {}),
        "backup_contents": _json_loads_safe(str(row["backup_contents_json"] or "{}"), {}),
        "baseline_score": _json_loads_safe(str(row["baseline_score_json"] or "{}"), {}),
        "probe_score": _json_loads_safe(str(row["probe_score_json"] or "{}"), {}),
        "security_invariants_ok": bool(row["security_invariants_ok"]),
        "security_notes": str(row["security_notes"]),
        "summary": str(row["summary"]),
        "lesson_ids": _json_loads_safe(str(row["lesson_ids_json"] or "[]"), []),
        "trigger": str(row["trigger"]),
        "created_at": str(row["created_at"]),
        "reviewed_by": str(row["reviewed_by"]),
        "reviewed_at": str(row["reviewed_at"]),
        "applied_at": str(row["applied_at"]),
        "rolled_back_at": str(row["rolled_back_at"]),
        "review_reason": str(row["review_reason"]),
    }


def _row_to_config(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        return {
            "enabled": False,
            "cron_expr": DEFAULT_OPTIMIZER_CRON,
            "timezone": DEFAULT_TIMEZONE,
            "mode": "dry_run_mock",
            "timeout_seconds": DEFAULT_OPTIMIZER_TIMEOUT_SECONDS,
            "last_run_at": "",
            "last_status": "",
            "last_error": "",
            "updated_by": "",
            "updated_at": "",
        }
    return {
        "enabled": bool(row["enabled"]),
        "cron_expr": str(row["cron_expr"] or DEFAULT_OPTIMIZER_CRON),
        "timezone": str(row["timezone"] or DEFAULT_TIMEZONE),
        "mode": str(row["mode"] or "dry_run_mock"),
        "timeout_seconds": int(row["timeout_seconds"] or DEFAULT_OPTIMIZER_TIMEOUT_SECONDS),
        "last_run_at": str(row["last_run_at"] or ""),
        "last_status": str(row["last_status"] or ""),
        "last_error": str(row["last_error"] or ""),
        "updated_by": str(row["updated_by"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


class HarnessOptimizerStore:
    """SQLite persistence for Harness Optimizer regression cases, proposals, and schedule config."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._schema_ready = False

    def _ensure_schema_conn(self, conn: sqlite3.Connection) -> None:
        if self._schema_ready:
            return
        conn.executescript(_OPTIMIZER_SCHEMA_SQL)
        conn.execute(
            """
            INSERT OR IGNORE INTO harness_optimizer_config (
                id, enabled, cron_expr, timezone, mode, timeout_seconds
            ) VALUES (1, 0, ?, ?, 'dry_run_mock', ?)
            """,
            (DEFAULT_OPTIMIZER_CRON, DEFAULT_TIMEZONE, DEFAULT_OPTIMIZER_TIMEOUT_SECONDS),
        )
        self._schema_ready = True

    async def create_regression_case(
        self,
        *,
        name: str,
        domain: str = "general",
        user_message: str,
        expected_tool: str = "",
        must_include: str = "",
        must_not_include: str = "",
        enabled: bool = True,
        created_by: str = "owner",
    ) -> dict[str, Any]:
        clean_name = scrub_experience_text(name, max_chars=120)
        clean_domain = normalize_domain(domain)
        clean_message = scrub_experience_text(user_message, max_chars=600)
        clean_tool = scrub_experience_text(expected_tool, max_chars=80)
        clean_include = scrub_experience_text(must_include, max_chars=240)
        clean_exclude = scrub_experience_text(must_not_include, max_chars=240)
        if not clean_name:
            raise ValueError("Regression case 'name' cannot be empty after scrubbing.")
        if not clean_message:
            raise ValueError("Regression case 'user_message' cannot be empty after scrubbing.")

        case_id = f"hrc_{uuid4().hex[:10]}"
        now = _utc_now_iso()
        actor = str(created_by or "owner").strip() or "owner"

        def _insert() -> dict[str, Any]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                conn.execute(
                    """
                    INSERT INTO harness_regression_cases (
                        case_id, name, domain, user_message, expected_tool,
                        must_include, must_not_include, enabled, created_by,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        case_id,
                        clean_name,
                        clean_domain,
                        clean_message,
                        clean_tool,
                        clean_include,
                        clean_exclude,
                        1 if enabled else 0,
                        actor,
                        now,
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM harness_regression_cases WHERE case_id = ?",
                    (case_id,),
                ).fetchone()
                conn.commit()
                assert row is not None
                return _row_to_case(row)

        return await run_db(_insert)

    async def list_regression_cases(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        def _list() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                where = "WHERE enabled = 1" if enabled_only else ""
                rows = conn.execute(
                    f"SELECT * FROM harness_regression_cases {where} ORDER BY updated_at DESC, case_id ASC"
                ).fetchall()
                return [_row_to_case(r) for r in rows]

        return await run_db(_list)

    async def delete_regression_case(self, case_id: str) -> bool:
        clean_id = str(case_id or "").strip()
        if not clean_id:
            return False

        def _delete() -> bool:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                cur = conn.execute(
                    "DELETE FROM harness_regression_cases WHERE case_id = ?",
                    (clean_id,),
                )
                conn.commit()
                return cur.rowcount > 0

        return await run_db(_delete)

    async def create_proposal(
        self,
        *,
        mode: OptimizerMode,
        target_files: Sequence[str],
        unified_diff: str,
        proposed_contents: Mapping[str, str],
        baseline_score: Mapping[str, Any],
        probe_score: Mapping[str, Any],
        security_invariants_ok: bool,
        security_notes: str = "",
        summary: str = "",
        lesson_ids: Sequence[str] = (),
        trigger: OptimizerTrigger = "manual",
    ) -> dict[str, Any]:
        if mode not in VALID_OPTIMIZER_MODES:
            raise ValueError(f"Unsupported optimizer mode: {mode!r}")
        if trigger not in VALID_OPTIMIZER_TRIGGERS:
            raise ValueError(f"Unsupported optimizer trigger: {trigger!r}")

        proposal_id = f"hprop_{uuid4().hex[:10]}"
        now = _utc_now_iso()

        def _insert() -> dict[str, Any]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                conn.execute(
                    """
                    INSERT INTO harness_proposals (
                        proposal_id, status, mode, target_files_json, unified_diff,
                        proposed_contents_json, backup_contents_json,
                        baseline_score_json, probe_score_json,
                        security_invariants_ok, security_notes, summary,
                        lesson_ids_json, trigger, created_at
                    ) VALUES (?, 'pending_review', ?, ?, ?, ?, '{}', ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        proposal_id,
                        mode,
                        json.dumps(list(target_files), ensure_ascii=False),
                        unified_diff,
                        json.dumps(dict(proposed_contents), ensure_ascii=False),
                        json.dumps(dict(baseline_score), ensure_ascii=False),
                        json.dumps(dict(probe_score), ensure_ascii=False),
                        1 if security_invariants_ok else 0,
                        str(security_notes or "").strip(),
                        str(summary or "").strip(),
                        json.dumps(list(lesson_ids), ensure_ascii=False),
                        trigger,
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM harness_proposals WHERE proposal_id = ?",
                    (proposal_id,),
                ).fetchone()
                conn.commit()
                assert row is not None
                return _row_to_proposal(row)

        return await run_db(_insert)

    async def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        clean_id = str(proposal_id or "").strip()
        if not clean_id:
            return None

        def _get() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                row = conn.execute(
                    "SELECT * FROM harness_proposals WHERE proposal_id = ?",
                    (clean_id,),
                ).fetchone()
                return _row_to_proposal(row) if row is not None else None

        return await run_db(_get)

    async def list_proposals(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 200))
        status_filter = str(status or "").strip().lower() or None
        if status_filter is not None and status_filter not in VALID_PROPOSAL_STATUSES:
            raise ValueError(f"Invalid proposal status filter: {status!r}")

        def _list() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                if status_filter is not None:
                    rows = conn.execute(
                        "SELECT * FROM harness_proposals WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                        (status_filter, capped),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM harness_proposals ORDER BY created_at DESC LIMIT ?",
                        (capped,),
                    ).fetchall()
                return [_row_to_proposal(r) for r in rows]

        return await run_db(_list)

    async def count_proposals_by_status(self) -> dict[str, int]:
        def _counts() -> dict[str, int]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                counts = {
                    "total": 0,
                    "pending_review": 0,
                    "applied": 0,
                    "rejected": 0,
                    "rolled_back": 0,
                }
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM harness_proposals GROUP BY status"
                ).fetchall():
                    st = str(row["status"])
                    cnt = int(row["cnt"])
                    counts["total"] += cnt
                    if st in counts:
                        counts[st] = cnt
                return counts

        return await run_db(_counts)

    async def mark_applied(
        self,
        proposal_id: str,
        *,
        backup_contents: Mapping[str, str | None],
        reviewed_by: str,
        review_reason: str = "",
    ) -> dict[str, Any] | None:
        now = _utc_now_iso()
        actor = str(reviewed_by or "owner").strip() or "owner"
        reason = str(review_reason or "").strip()[:500]

        def _update() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                applied_ts = now
                max_row = conn.execute(
                    "SELECT MAX(applied_at) AS max_ts FROM harness_proposals WHERE applied_at != ''"
                ).fetchone()
                max_ts = str(max_row["max_ts"] or "") if max_row is not None else ""
                if max_ts and applied_ts <= max_ts:
                    prev_dt = datetime.fromisoformat(max_ts.replace("Z", "+00:00"))
                    applied_ts = (prev_dt + timedelta(microseconds=1)).isoformat().replace("+00:00", "Z")
                cur = conn.execute(
                    """
                    UPDATE harness_proposals
                    SET status = 'applied',
                        backup_contents_json = ?,
                        reviewed_by = ?,
                        reviewed_at = ?,
                        applied_at = ?,
                        review_reason = ?
                    WHERE proposal_id = ? AND status = 'pending_review'
                    """,
                    (
                        json.dumps(dict(backup_contents), ensure_ascii=False),
                        actor,
                        applied_ts,
                        applied_ts,
                        reason,
                        proposal_id,
                    ),
                )
                if cur.rowcount == 0:
                    return None
                row = conn.execute(
                    "SELECT * FROM harness_proposals WHERE proposal_id = ?",
                    (proposal_id,),
                ).fetchone()
                conn.commit()
                return _row_to_proposal(row) if row is not None else None

        return await run_db(_update)

    async def mark_rejected(
        self,
        proposal_id: str,
        *,
        reviewed_by: str,
        review_reason: str = "",
    ) -> dict[str, Any] | None:
        now = _utc_now_iso()
        actor = str(reviewed_by or "owner").strip() or "owner"
        reason = str(review_reason or "").strip()[:500]

        def _update() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                cur = conn.execute(
                    """
                    UPDATE harness_proposals
                    SET status = 'rejected',
                        reviewed_by = ?,
                        reviewed_at = ?,
                        review_reason = ?
                    WHERE proposal_id = ? AND status = 'pending_review'
                    """,
                    (actor, now, reason, proposal_id),
                )
                if cur.rowcount == 0:
                    return None
                row = conn.execute(
                    "SELECT * FROM harness_proposals WHERE proposal_id = ?",
                    (proposal_id,),
                ).fetchone()
                conn.commit()
                return _row_to_proposal(row) if row is not None else None

        return await run_db(_update)

    async def mark_rolled_back(
        self,
        proposal_id: str,
        *,
        reviewed_by: str,
        review_reason: str = "",
    ) -> dict[str, Any] | None:
        now = _utc_now_iso()
        actor = str(reviewed_by or "owner").strip() or "owner"
        reason = str(review_reason or "").strip()[:500]

        def _update() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                cur = conn.execute(
                    """
                    UPDATE harness_proposals
                    SET status = 'rolled_back',
                        reviewed_by = ?,
                        rolled_back_at = ?,
                        review_reason = CASE WHEN ? != '' THEN ? ELSE review_reason END
                    WHERE proposal_id = ? AND status = 'applied'
                    """,
                    (actor, now, reason, reason, proposal_id),
                )
                if cur.rowcount == 0:
                    return None
                row = conn.execute(
                    "SELECT * FROM harness_proposals WHERE proposal_id = ?",
                    (proposal_id,),
                ).fetchone()
                conn.commit()
                return _row_to_proposal(row) if row is not None else None

        return await run_db(_update)

    async def get_config(self) -> dict[str, Any]:
        def _get() -> dict[str, Any]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                conn.commit()
                row = conn.execute("SELECT * FROM harness_optimizer_config WHERE id = 1").fetchone()
                return _row_to_config(row)

        return await run_db(_get)

    async def update_config(
        self,
        *,
        enabled: bool | None = None,
        cron_expr: str | None = None,
        timezone_name: str | None = None,
        mode: str | None = None,
        timeout_seconds: int | None = None,
        updated_by: str = "owner",
    ) -> dict[str, Any]:
        current = await self.get_config()
        next_enabled = current["enabled"] if enabled is None else bool(enabled)
        next_cron = current["cron_expr"] if cron_expr is None else parse_cron_expression(cron_expr).expression
        next_tz = current["timezone"] if timezone_name is None else str(timezone_name).strip()
        validate_timezone(next_tz)
        next_mode = current["mode"] if mode is None else str(mode).strip().lower()
        if next_mode not in VALID_OPTIMIZER_MODES:
            raise ValueError(f"Unsupported optimizer mode: {mode!r}")
        next_timeout = current["timeout_seconds"] if timeout_seconds is None else int(timeout_seconds)
        if not (MIN_OPTIMIZER_TIMEOUT_SECONDS <= next_timeout <= MAX_OPTIMIZER_TIMEOUT_SECONDS):
            raise ValueError(
                f"timeout_seconds must be between {MIN_OPTIMIZER_TIMEOUT_SECONDS} and {MAX_OPTIMIZER_TIMEOUT_SECONDS}"
            )
        now = _utc_now_iso()
        actor = str(updated_by or "owner").strip() or "owner"

        def _write() -> dict[str, Any]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                conn.execute(
                    """
                    UPDATE harness_optimizer_config
                    SET enabled = ?, cron_expr = ?, timezone = ?, mode = ?,
                        timeout_seconds = ?, updated_by = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (
                        1 if next_enabled else 0,
                        next_cron,
                        next_tz,
                        next_mode,
                        next_timeout,
                        actor,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM harness_optimizer_config WHERE id = 1").fetchone()
                conn.commit()
                return _row_to_config(row)

        return await run_db(_write)

    async def record_run_outcome(
        self,
        *,
        status: str,
        error: str = "",
        ran_at: str | None = None,
    ) -> dict[str, Any]:
        ts = ran_at or _utc_now_iso()
        clean_status = str(status or "").strip()[:64]
        clean_err = str(error or "").strip()[:800]

        def _write() -> dict[str, Any]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                conn.execute(
                    """
                    UPDATE harness_optimizer_config
                    SET last_run_at = ?, last_status = ?, last_error = ?
                    WHERE id = 1
                    """,
                    (ts, clean_status, clean_err),
                )
                row = conn.execute("SELECT * FROM harness_optimizer_config WHERE id = 1").fetchone()
                conn.commit()
                return _row_to_config(row)

        return await run_db(_write)

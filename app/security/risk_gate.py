from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from agent_framework import (
    FunctionInvocationContext,
    FunctionMiddleware,
    MiddlewareTermination,
)
from pydantic import ValidationError

from app.api.schemas import ApprovalRequestDTO, ToolCallDTO
from app.bridges.store import BridgeStore
from app.core.config import Settings
from app.core.telemetry import TurnTelemetry
from app.desktop.guards import (
    CURATED_ACTION_TOOLS,
    CURATED_OBSERVATION_TOOLS,
    is_direct_desktop_owner,
)
from app.memory.db import connect_db, run_db
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger, ReceiptOutcome
from app.security.secret_guard import contains_secret_or_connection_string
from app.tools.sandbox import resolve_user_sandbox_path
from app.tools.web_learning import get_runtime_web_policy, validate_external_https_url

RiskTier = Literal["low", "medium", "high"]
APPROVAL_TTL_MINUTES = 15
logger = logging.getLogger(__name__)

_SANDBOX_PATH_ARG_BY_TOOL: dict[str, str] = {
    "list_sandbox_files": "sub_dir",
    "read_sandbox_file": "path",
    "write_personal_note": "filename",
    "delete_sandbox_file": "path",
}

TOOL_RISK_TIERS: dict[str, RiskTier] = {
    "get_current_datetime": "low",
    "list_sandbox_files": "low",
    "read_sandbox_file": "low",
    "search_personal_knowledge": "low",
    "recall_user_facts": "low",
    "web_search": "low",
    "fetch_webpage": "low",
    "write_personal_note": "medium",
    "manage_todo_task": "medium",
    "remember_user_fact": "medium",
    "forget_user_fact": "medium",
    "learn_knowledge_note": "medium",
    "delete_sandbox_file": "high",
    "list_connected_devices": "low",
    "control_connected_device": "low",
    "read_device_notifications": "low",
    "read_device_calendar": "low",
    "create_device_calendar_event": "medium",
    "search_device_contacts": "low",
    "set_device_alarm_or_timer": "low",
    "launch_device_app_or_map": "low",
    "schedule_routine": "medium",
    "list_scheduled_routines": "low",
    "pause_scheduled_routine": "medium",
    "resume_scheduled_routine": "medium",
    "cancel_scheduled_routine": "medium",
    "run_morning_digest_now": "medium",
    "list_google_calendar_events": "low",
    "create_google_calendar_event": "medium",
    "list_google_tasks": "low",
    "create_google_task": "medium",
    "list_unread_gmail_summaries": "low",
    **{name: "low" for name in CURATED_OBSERVATION_TOOLS},
    **{name: "high" for name in CURATED_ACTION_TOOLS},
}

_COMPANION_DEVICE_TOOLS = frozenset(
    {
        "read_device_notifications",
        "read_device_calendar",
        "create_device_calendar_event",
        "search_device_contacts",
        "set_device_alarm_or_timer",
        "launch_device_app_or_map",
    }
)
_COMPANION_PRIVATE_READ_TOOLS = frozenset(
    {
        "read_device_notifications",
        "read_device_calendar",
        "search_device_contacts",
    }
)

_GOOGLE_PRIVATE_READ_TOOLS = frozenset(
    {
        "list_google_calendar_events",
        "list_google_tasks",
        "list_unread_gmail_summaries",
    }
)
_GOOGLE_WRITE_TOOLS = frozenset(
    {
        "create_google_calendar_event",
        "create_google_task",
    }
)
_DESKTOP_OBSERVATION_TOOLS = frozenset(CURATED_OBSERVATION_TOOLS)
_DESKTOP_ACTION_TOOLS = frozenset(CURATED_ACTION_TOOLS)
_DESKTOP_TOOLS = _DESKTOP_OBSERVATION_TOOLS | _DESKTOP_ACTION_TOOLS

_WEB_EGRESS_TOOLS = frozenset({"web_search", "fetch_webpage"})
_LOCAL_MUTATION_TOOLS = frozenset(
    {
        "write_personal_note",
        "manage_todo_task",
        "remember_user_fact",
        "forget_user_fact",
        "learn_knowledge_note",
        "delete_sandbox_file",
        "control_connected_device",
        "create_device_calendar_event",
        "create_google_calendar_event",
        "create_google_task",
        "schedule_routine",
        "pause_scheduled_routine",
        "resume_scheduled_routine",
        "cancel_scheduled_routine",
        "run_morning_digest_now",
        *_DESKTOP_ACTION_TOOLS,
    }
)
_ALWAYS_PRIVATE_READ_TOOLS = frozenset(
    {
        "read_sandbox_file",
        "list_sandbox_files",
        "recall_user_facts",
        "run_morning_digest_now",
        *_COMPANION_PRIVATE_READ_TOOLS,
        *_GOOGLE_PRIVATE_READ_TOOLS,
        *_DESKTOP_OBSERVATION_TOOLS,
    }
)
_SECRET_PERSIST_BLOCKED_TOOLS = frozenset(
    {
        "remember_user_fact",
        "learn_knowledge_note",
        "write_personal_note",
        "create_google_calendar_event",
        "create_google_task",
        "desktop_type",
        "desktop_set_value",
        "desktop_press",
        "desktop_launch",
    }
)


def session_has_companion_private_history(session: Any) -> bool:
    """Return True if the session read private Companion Device contacts, calendar, or notifications."""
    state = getattr(session, "state", None)
    if not isinstance(state, dict):
        return False
    if state.get("companion_private_tainted"):
        return True
    in_mem = state.get("in_memory")
    messages = (
        in_mem.get("messages", [])
        if isinstance(in_mem, dict)
        else state.get("messages", [])
    )
    if not isinstance(messages, list):
        return False
    for msg in messages:
        contents = (
            getattr(msg, "contents", None)
            if not isinstance(msg, dict)
            else msg.get("contents", [])
        ) or []
        for item in contents:
            c_type = item.get("type") if isinstance(item, dict) else getattr(item, "type", "")
            if c_type == "function_call":
                name = item.get("name") if isinstance(item, dict) else getattr(item, "name", "")
                if name in _COMPANION_PRIVATE_READ_TOOLS:
                    return True
    return False


def session_has_private_history(session: Any) -> bool:
    """Check whether prior turns loaded unmasked private files, memories, or active RAG documents."""
    state = getattr(session, "state", None)
    if not isinstance(state, dict):
        return False
    if state.get("private_data_tainted"):
        return True
    in_mem = state.get("in_memory")
    messages = (
        in_mem.get("messages", [])
        if isinstance(in_mem, dict)
        else state.get("messages", [])
    )
    if not isinstance(messages, list):
        return False
    for msg in messages:
        props = (
            msg.get("additional_properties")
            if isinstance(msg, dict)
            else getattr(msg, "additional_properties", None)
        )
        is_stale = bool(isinstance(props, dict) and props.get("kb_stale"))
        contents = (
            getattr(msg, "contents", None)
            if not isinstance(msg, dict)
            else msg.get("contents", [])
        ) or []
        for item in contents:
            c_type = item.get("type") if isinstance(item, dict) else getattr(item, "type", "")
            if c_type == "function_call":
                name = item.get("name") if isinstance(item, dict) else getattr(item, "name", "")
                if name in _ALWAYS_PRIVATE_READ_TOOLS:
                    return True
            elif c_type == "function_result" and not is_stale:
                res = item.get("result") if isinstance(item, dict) else getattr(item, "result", "")
                res_str = str(res or "")
                if "<user_document" in res_str or "<untrusted_desktop_observation" in res_str:
                    return True
    return False


def session_has_untrusted_external_history(session: Any) -> bool:
    """Return True if the session state recorded untrusted external web or notification content."""
    state = getattr(session, "state", None)
    if not isinstance(state, dict):
        return False
    if state.get("untrusted_external_tainted"):
        return True
    in_mem = state.get("in_memory")
    messages = (
        in_mem.get("messages", [])
        if isinstance(in_mem, dict)
        else state.get("messages", [])
    )
    if not isinstance(messages, list) or not messages:
        return False
    # Inspect tail after the latest user turn
    last_user_idx = -1
    for idx, msg in enumerate(messages):
        role = msg.get("role") if isinstance(msg, dict) else getattr(msg, "role", "")
        if role == "user":
            last_user_idx = idx
    tail = messages[last_user_idx:] if last_user_idx >= 0 else messages
    for msg in tail:
        contents = (
            getattr(msg, "contents", None)
            if not isinstance(msg, dict)
            else msg.get("contents", [])
        ) or []
        for item in contents:
            c_type = item.get("type") if isinstance(item, dict) else getattr(item, "type", "")
            if c_type == "function_result":
                res = str((item.get("result") if isinstance(item, dict) else getattr(item, "result", "")) or "")
                if (
                    "<untrusted_web_source" in res
                    or "<untrusted_notification" in res
                    or "<untrusted_gmail_summary" in res
                    or "<untrusted_desktop_observation" in res
                    or "[Nguồn ngoài không tin cậy / Taint Lock]" in res
                ):
                    return True
    return False


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def get_tool_risk_tier(tool_name: str, tool_obj: Any = None) -> RiskTier:
    if tool_name in _DESKTOP_ACTION_TOOLS:
        return "high"
    extra = getattr(tool_obj, "additional_properties", None)
    if isinstance(extra, dict) and extra.get("risk_tier") in ("low", "medium", "high"):
        return extra["risk_tier"]
    return TOOL_RISK_TIERS.get(tool_name, "high")


def is_system_owner_only_tool(tool_name: str, tool_obj: Any = None) -> bool:
    extra = getattr(tool_obj, "additional_properties", None)
    if isinstance(extra, dict) and (
        extra.get("source") == "mcp" or extra.get("owner_only") is True
    ):
        return True
    if tool_name.startswith("mcp_") or tool_name in _DESKTOP_TOOLS:
        return True
    return tool_name not in TOOL_RISK_TIERS


def _normalize_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, Mapping):
        return dict(raw_args)
    if hasattr(raw_args, "model_dump"):
        return dict(raw_args.model_dump())
    return {"value": str(raw_args)} if raw_args is not None else {}


def _stringify_result(raw_res: Any) -> str:
    if isinstance(raw_res, list):
        return "".join(str(getattr(item, "text", item)) for item in raw_res)
    return str(raw_res) if raw_res is not None else ""


class ApprovalStore:
    """SQLite persistence for Human-in-the-Loop HIGH-risk Approval Requests."""

    def __init__(self, db_path: Path, ttl_minutes: int = APPROVAL_TTL_MINUTES) -> None:
        self.db_path = db_path
        self.ttl_minutes = ttl_minutes

    async def expire_stale(self, now_iso: str | None = None) -> int:
        cutoff = now_iso or _to_iso(_utc_now())

        def _expire() -> int:
            with connect_db(self.db_path) as conn:
                cur = conn.execute(
                    "UPDATE pending_approvals SET status = 'expired', "
                    "decision_reason = 'Approval window expired' "
                    "WHERE status = 'pending' AND expires_at <= ?",
                    (cutoff,),
                )
                conn.commit()
                return cur.rowcount

        return await run_db(_expire)

    async def cancel_pending_for_session(self, session_id: str) -> int:
        await self.expire_stale()

        def _cancel() -> int:
            with connect_db(self.db_path) as conn:
                cur = conn.execute(
                    "UPDATE pending_approvals SET status = 'cancelled', "
                    "decision_reason = 'Cancelled due to new user turn in session' "
                    "WHERE session_id = ? AND status = 'pending'",
                    (session_id,),
                )
                conn.commit()
                return cur.rowcount

        return await run_db(_cancel)

    async def cancel_pending_for_tools(
        self,
        tool_names: set[str] | frozenset[str],
        reason: str,
    ) -> int:
        names = sorted({str(t).strip() for t in tool_names if str(t).strip()})
        if not names:
            return 0
        await self.expire_stale()
        clean_reason = reason.strip()[:500] or "Cancelled by policy"
        placeholders = ",".join("?" for _ in names)

        def _cancel() -> int:
            with connect_db(self.db_path) as conn:
                cur = conn.execute(
                    f"UPDATE pending_approvals SET status = 'cancelled', "
                    f"decision_reason = ? "
                    f"WHERE status = 'pending' AND tool_name IN ({placeholders})",
                    (clean_reason, *names),
                )
                conn.commit()
                return cur.rowcount

        return await run_db(_cancel)

    async def create_pending(
        self,
        *,
        session_id: str,
        user_id: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        risk_tier: RiskTier,
        requires_owner: bool,
        taint_source: str | None = None,
        companion_device_id: str | None = None,
        expires_at_override: str | None = None,
    ) -> ApprovalRequestDTO:
        now = _utc_now()
        created_iso = _to_iso(now)
        expires_iso = expires_at_override or _to_iso(now + timedelta(minutes=self.ttl_minutes))
        approval_id = f"appr_{uuid4().hex[:8]}"
        args_dict = dict(arguments)
        args_json = json.dumps(args_dict, ensure_ascii=False)
        clean_taint = (taint_source or "").strip()
        clean_comp_did = (companion_device_id or "").strip()

        def _insert() -> None:
            with connect_db(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO pending_approvals (
                        approval_id, session_id, user_id, tool_name, arguments_json,
                        risk_tier, requires_owner, taint_source, companion_device_id,
                        status, created_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        approval_id,
                        session_id,
                        user_id,
                        tool_name,
                        args_json,
                        risk_tier,
                        1 if requires_owner else 0,
                        clean_taint,
                        clean_comp_did,
                        created_iso,
                        expires_iso,
                    ),
                )
                conn.commit()

        await run_db(_insert)
        return ApprovalRequestDTO(
            approval_id=approval_id,
            tool_name=tool_name,
            arguments=args_dict,
            risk_tier=risk_tier,
            expires_at=expires_iso,
            taint_source=clean_taint or None,
        )

    async def get_by_id(self, approval_id: str) -> dict[str, Any] | None:
        await self.expire_stale()

        def _get() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM pending_approvals WHERE approval_id = ?",
                    (approval_id,),
                ).fetchone()
                if row is None:
                    return None
                item = dict(row)
                item["arguments"] = json.loads(item.pop("arguments_json") or "{}")
                item["requires_owner"] = bool(item["requires_owner"])
                item["taint_source"] = str(item.get("taint_source") or "") or None
                item["companion_device_id"] = str(item.get("companion_device_id") or "") or None
                return item

        return await run_db(_get)

    async def list_pending(self, user: Principal) -> list[dict[str, Any]]:
        await self.expire_stale()

        def _list() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                if user.is_owner:
                    rows = conn.execute(
                        "SELECT * FROM pending_approvals WHERE status = 'pending' "
                        "ORDER BY created_at DESC"
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM pending_approvals "
                        "WHERE status = 'pending' AND user_id = ? AND requires_owner = 0 "
                        "ORDER BY created_at DESC",
                        (user.user_id,),
                    ).fetchall()
                results: list[dict[str, Any]] = []
                for r in rows:
                    item = dict(r)
                    item["arguments"] = json.loads(item.pop("arguments_json") or "{}")
                    item["requires_owner"] = bool(item["requires_owner"])
                    item["taint_source"] = str(item.get("taint_source") or "") or None
                    comp_did = str(item.get("companion_device_id") or "") or None
                    item["companion_device_id"] = comp_did
                    is_comp_bound = bool(
                        comp_did or str(item["tool_name"]) in _COMPANION_DEVICE_TOOLS
                    )
                    if is_comp_bound and (
                        user.impersonated_by is not None
                        or str(item["user_id"]) != user.user_id
                    ):
                        continue
                    results.append(item)
                return results

        return await run_db(_list)

    async def list_all_for_owner(
        self,
        *,
        status_filter: str = "all",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        await self.expire_stale()
        capped = max(1, min(limit, 500))

        def _list_all() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                if status_filter and status_filter != "all":
                    rows = conn.execute(
                        "SELECT * FROM pending_approvals WHERE status = ? "
                        "ORDER BY created_at DESC LIMIT ?",
                        (status_filter, capped),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM pending_approvals ORDER BY created_at DESC LIMIT ?",
                        (capped,),
                    ).fetchall()
                results: list[dict[str, Any]] = []
                for r in rows:
                    item = dict(r)
                    item["arguments"] = json.loads(item.pop("arguments_json") or "{}")
                    item["requires_owner"] = bool(item["requires_owner"])
                    item["taint_source"] = str(item.get("taint_source") or "") or None
                    item["companion_device_id"] = str(item.get("companion_device_id") or "") or None
                    results.append(item)
                return results

        return await run_db(_list_all)

    async def mark_decided(
        self,
        approval_id: str,
        *,
        decision_status: Literal["approved", "rejected"],
        reason: str,
        approval_receipt_hash: str,
    ) -> bool:
        await self.expire_stale()

        def _update() -> bool:
            with connect_db(self.db_path) as conn:
                cur = conn.execute(
                    """
                    UPDATE pending_approvals
                    SET status = ?, decision_reason = ?, approval_receipt_hash = ?
                    WHERE approval_id = ? AND status = 'pending'
                    """,
                    (decision_status, reason.strip()[:500], approval_receipt_hash, approval_id),
                )
                conn.commit()
                return cur.rowcount > 0

        return await run_db(_update)


class RiskGateMiddleware(FunctionMiddleware):
    """Enforces 3-tier HITL risk gating, Taint Lock, 1-retry self-healing, and Ed25519 receipt signing."""

    def __init__(
        self,
        *,
        user: Principal | None = None,
        session_id: str = "",
        sandbox_dir: Path | None = None,
        settings: Settings | None = None,
        session_has_private_data: bool = False,
        session_has_companion_private_data: bool = False,
        session_has_untrusted_external_data: bool = False,
        companion_device_id: str | None = None,
        secret_input_detected: bool = False,
        ledger: ReceiptLedger | None = None,
        approval_store: ApprovalStore | None = None,
        experience_store: Any | None = None,
        telemetry: TurnTelemetry | None = None,
        approval_target_user_id: str | None = None,
        approval_requires_owner: bool = False,
        receipt_metadata: Mapping[str, Any] | None = None,
    ) -> None:
        self.user = user or Principal.from_user_id("owner")
        self.session_id = session_id
        self.sandbox_dir = sandbox_dir or (settings.sandbox_dir if settings is not None else None)
        self.settings = settings
        self.session_has_private_data = session_has_private_data
        self.session_has_companion_private_data = session_has_companion_private_data
        self.session_has_untrusted_external_data = bool(session_has_untrusted_external_data)
        self.companion_device_id = (companion_device_id or "").strip() or None
        self.secret_input_detected = secret_input_detected
        self.ledger = ledger
        self.approval_store = approval_store
        self.experience_store = experience_store
        self.telemetry = telemetry
        self.approval_target_user_id = (approval_target_user_id or "").strip() or None
        self.approval_requires_owner = bool(approval_requires_owner)
        self.receipt_metadata = dict(receipt_metadata) if receipt_metadata else None
        self.calls: list[ToolCallDTO] = []
        self.sse_events: list[tuple[str, dict[str, Any]]] = []
        self.pending_approval: ApprovalRequestDTO | None = None
        self._failure_counts: dict[str, int] = {}
        self.private_data_tainted = False
        self.companion_private_tainted = False
        self.untrusted_web_tainted = False
        self.untrusted_external_tainted = bool(session_has_untrusted_external_data)
        self._tool_companion_device_id: str | None = None

    def can_auto_fallback_web(self) -> bool:
        # Per-turn Taint Lock (GLOSSARY.md): Python direct fallback sends ONLY the raw user_message
        # (never an LLM-generated query), so prior-turn session history cannot leak into the request.
        # LLM-initiated web_search/fetch_webpage calls remain strictly gated in process().
        return bool(
            not self.private_data_tainted
            and not self.companion_private_tainted
            and not self.session_has_companion_private_data
            and not (self.untrusted_external_tainted and self.session_has_private_data)
            and not self.secret_input_detected
        )

    async def execute_recorded_tool(
        self,
        tool_obj: Any,
        args_dict: dict[str, Any],
        *,
        mark_web_tainted: bool = False,
    ) -> str:
        fn_name = str(getattr(tool_obj, "name", "tool"))
        tier = get_tool_risk_tier(fn_name, tool_obj)
        record = ToolCallDTO(tool_name=fn_name, risk_tier=tier)
        self.calls.append(record)
        self.sse_events.append(
            ("tool_call", {"tool_name": fn_name, "risk_tier": tier, "phase": "start"})
        )
        outcome: ReceiptOutcome = "executed"
        sse_outcome = "ok"
        res_str = ""
        caught_exc: BaseException | None = None
        try:
            raw_res = await tool_obj.invoke(arguments=args_dict)
            res_str = _stringify_result(raw_res)
            if mark_web_tainted or fn_name in _WEB_EGRESS_TOOLS:
                self.untrusted_web_tainted = True
            elif fn_name in _GOOGLE_PRIVATE_READ_TOOLS:
                self.private_data_tainted = True
                if fn_name == "list_unread_gmail_summaries" or "<untrusted_gmail_summary" in res_str:
                    self.untrusted_web_tainted = True
                    self.untrusted_external_tainted = True
            elif fn_name in _GOOGLE_WRITE_TOOLS:
                self.private_data_tainted = True
            elif fn_name in _DESKTOP_OBSERVATION_TOOLS or "<untrusted_desktop_observation" in res_str:
                self.private_data_tainted = True
                self.untrusted_web_tainted = True
                self.untrusted_external_tainted = True
            elif fn_name == "run_morning_digest_now":
                self.private_data_tainted = True
                if (
                    "<untrusted_web_source" in res_str
                    or "[Nguồn ngoài không tin cậy / Taint Lock]" in res_str
                ):
                    self.untrusted_web_tainted = True
                    self.untrusted_external_tainted = True
            elif fn_name == "search_personal_knowledge" and "<user_document" in res_str:
                self.private_data_tainted = True
        except PermissionError as exc:
            outcome = "denied"
            sse_outcome = "denied"
            caught_exc = exc
            res_str = f"AccessDenied: {exc}"
            raise
        except Exception as exc:
            outcome = "error"
            sse_outcome = "error_final"
            caught_exc = exc
            res_str = f"ToolError: {exc}"
            raise
        finally:
            await self._record_receipt(
                fn_name=fn_name,
                tier=tier,
                outcome=outcome,
                args_dict=args_dict,
                result_obj=res_str,
                record=record,
                tool_obj=tool_obj,
                experience_error_text=str(caught_exc) if caught_exc is not None else res_str,
                experience_exc=caught_exc,
            )
            self.sse_events.append(
                (
                    "tool_call",
                    {
                        "tool_name": fn_name,
                        "risk_tier": tier,
                        "phase": "end",
                        "outcome": sse_outcome,
                        "receipt_seq": record.receipt_seq,
                    },
                )
            )
        return res_str

    async def execute_fallback_web_search(self, web_tool: Any, query: str) -> str:
        if not self.can_auto_fallback_web():
            raise PermissionError("Taint Lock active: cannot auto-run web_search after private data access.")
        return await self.execute_recorded_tool(
            web_tool,
            {"query": query, "max_results": 4},
            mark_web_tainted=True,
        )

    async def _deny_tool_call(
        self,
        *,
        context: FunctionInvocationContext,
        fn_name: str,
        tier: RiskTier,
        args_dict: dict[str, Any],
        denied_msg: str,
        record: ToolCallDTO,
    ) -> None:
        context.result = denied_msg
        await self._record_receipt(
            fn_name=fn_name,
            tier=tier,
            outcome="denied",
            args_dict=args_dict,
            result_obj=denied_msg,
            record=record,
            tool_obj=context.function,
        )
        self.sse_events.append(
            (
                "tool_call",
                {
                    "tool_name": fn_name,
                    "risk_tier": tier,
                    "phase": "end",
                    "outcome": "denied",
                    "receipt_seq": record.receipt_seq,
                },
            )
        )

    def _resolve_receipt_device_id(self, fn_name: str, tool_obj: Any = None) -> str | None:
        extra = getattr(tool_obj, "additional_properties", None)
        if isinstance(extra, dict):
            bound = str(extra.get("companion_device_id") or "").strip()
            if bound:
                self._tool_companion_device_id = bound
                return bound
        if self.companion_device_id:
            return self.companion_device_id
        if self._tool_companion_device_id and (
            fn_name in _COMPANION_DEVICE_TOOLS
            or self.companion_private_tainted
            or self.untrusted_external_tainted
        ):
            return self._tool_companion_device_id
        return None

    async def _maybe_capture_experience(
        self,
        *,
        fn_name: str,
        outcome: ReceiptOutcome,
        args_dict: Mapping[str, Any],
        error_text: str,
        exc: BaseException | None = None,
    ) -> None:
        if self.experience_store is None or outcome not in ("error", "denied"):
            return
        if (
            self.untrusted_web_tainted
            or self.untrusted_external_tainted
            or self.session_has_untrusted_external_data
            or self.secret_input_detected
            or self.private_data_tainted
            or self.companion_private_tainted
        ):
            return
        try:
            await self.experience_store.capture_tool_failure(
                tool_name=fn_name,
                outcome=outcome,
                args_dict=args_dict,
                error_text=error_text,
                exc=exc,
            )
        except Exception as capture_exc:  # noqa: BLE001
            logger.warning("Experience auto-capture skipped for '%s': %s", fn_name, capture_exc)

    async def _record_receipt(
        self,
        *,
        fn_name: str,
        tier: RiskTier,
        outcome: ReceiptOutcome,
        args_dict: dict[str, Any],
        result_obj: Any,
        record: ToolCallDTO,
        tool_obj: Any = None,
        experience_error_text: str | None = None,
        experience_exc: BaseException | None = None,
    ) -> None:
        if self.telemetry is not None:
            self.telemetry.record_tool(outcome)
        if self.ledger is not None:
            dev_id = self._resolve_receipt_device_id(fn_name, tool_obj)
            rec = await self.ledger.append_receipt(
                receipt_type="agent.tool_call.v1",
                user_id=self.user.user_id,
                session_id=self.session_id,
                tool_name=fn_name,
                risk_tier=tier,
                outcome=outcome,
                args_obj=args_dict,
                result_obj=result_obj,
                impersonated_by=self.user.impersonated_by,
                device_id=dev_id,
                metadata=self.receipt_metadata,
            )
            record.receipt_seq = int(rec["sequence"])
        if outcome in ("error", "denied"):
            err_text = (
                experience_error_text
                if experience_error_text is not None
                else _stringify_result(result_obj)
            )
            await self._maybe_capture_experience(
                fn_name=fn_name,
                outcome=outcome,
                args_dict=args_dict,
                error_text=err_text,
                exc=experience_exc,
            )

    async def process(
        self,
        context: FunctionInvocationContext,
        call_next: Callable[[], Awaitable[None]],
    ) -> None:
        fn_name = context.function.name
        tier = get_tool_risk_tier(fn_name, context.function)
        args_dict = _normalize_args(context.arguments)
        force_requires_owner = False
        taint_source: str | None = None
        untrusted_tainted = bool(
            self.untrusted_web_tainted
            or self.untrusted_external_tainted
            or self.session_has_untrusted_external_data
        )
        connected_device_denial: str | None = None

        # Pre-resolve Connected Device Access Policy and dynamic per-device Risk Tier
        if fn_name in ("list_connected_devices", "control_connected_device") and self.settings is not None:
            raw_did = str(args_dict.get("device_id", "") or "").strip()
            if fn_name == "control_connected_device" or raw_did:
                bridge_store = BridgeStore(self.settings.data_dir / "ai_agent.db")
                try:
                    target_dev = await bridge_store.get_authorized_device_for_user(
                        self.user,
                        raw_did,
                    )
                    if fn_name == "control_connected_device":
                        tier = target_dev.risk_tier
                except PermissionError as exc:
                    if fn_name == "control_connected_device":
                        tier = "high"
                    connected_device_denial = f"AccessDenied: {exc}"
                except LookupError:
                    pass

        # Dynamic Taint Lock & Shared Learned Knowledge escalation
        if fn_name == "learn_knowledge_note":
            vis = str(args_dict.get("visibility", "private") or "private").strip().lower()
            if vis in ("public", "restricted"):
                tier = "high"
                force_requires_owner = True

        if fn_name in _WEB_EGRESS_TOOLS and (
            self.private_data_tainted
            or self.companion_private_tainted
            or self.session_has_companion_private_data
            or (untrusted_tainted and self.session_has_private_data)
        ):
            tier = "high"
            if self.companion_private_tainted or self.session_has_companion_private_data:
                taint_source = taint_source or "private_companion_data"
            else:
                taint_source = taint_source or "private_data_taint"

        if fn_name in _LOCAL_MUTATION_TOOLS and untrusted_tainted and connected_device_denial is None:
            tier = "high"
            taint_source = "untrusted_external_content"

        record = ToolCallDTO(tool_name=fn_name, risk_tier=tier)
        self.calls.append(record)
        self.sse_events.append(
            ("tool_call", {"tool_name": fn_name, "risk_tier": tier, "phase": "start"})
        )

        if connected_device_denial is not None:
            await self._deny_tool_call(
                context=context,
                fn_name=fn_name,
                tier=tier,
                args_dict=args_dict,
                denied_msg=connected_device_denial,
                record=record,
            )
            return

        # Pre-validate Owner-only & interactive-only desktop boundary (defense-in-depth for both LOW observation and HIGH action tools)
        is_unattended_routine = bool(
            self.session_id.startswith("routine:")
            or (self.receipt_metadata or {}).get("routine_id")
        )
        if fn_name in _DESKTOP_TOOLS and (
            not is_direct_desktop_owner(self.user) or is_unattended_routine
        ):
            denied_msg = (
                f"AccessDenied: Công cụ desktop '{fn_name}' bị chặn trong Scheduled Routine tự chạy."
                if is_unattended_routine
                else f"AccessDenied: Công cụ desktop '{fn_name}' chỉ dành riêng cho Owner."
            )
            await self._deny_tool_call(
                context=context,
                fn_name=fn_name,
                tier=tier,
                args_dict=args_dict,
                denied_msg=denied_msg,
                record=record,
            )
            return

        # Pre-validate sandbox boundary BEFORE entering FunctionTool.invoke() or creating HITL approvals
        if self.sandbox_dir is not None and fn_name in _SANDBOX_PATH_ARG_BY_TOOL:
            arg_key = _SANDBOX_PATH_ARG_BY_TOOL[fn_name]
            default_rel = "." if fn_name == "list_sandbox_files" else ""
            raw_rel = str(args_dict.get(arg_key, default_rel))
            try:
                resolve_user_sandbox_path(self.sandbox_dir, self.user.user_id, raw_rel)
            except PermissionError as exc:
                await self._deny_tool_call(
                    context=context,
                    fn_name=fn_name,
                    tier=tier,
                    args_dict=args_dict,
                    denied_msg=f"AccessDenied: {exc}",
                    record=record,
                )
                return

        # Pre-validate Secret & Connection-String Guard (prevent web exfiltration and plaintext secret storage)
        args_serialized = json.dumps(args_dict, ensure_ascii=False)
        if fn_name in _WEB_EGRESS_TOOLS and (
            self.secret_input_detected or contains_secret_or_connection_string(args_serialized)
        ):
            await self._deny_tool_call(
                context=context,
                fn_name=fn_name,
                tier=tier,
                args_dict=args_dict,
                denied_msg=(
                    "AccessDenied: Chặn truy vấn Web Source vì lượt chat hoặc tham số chứa "
                    "chuỗi kết nối Database / khóa bí mật (Secret Guard)."
                ),
                record=record,
            )
            return

        if fn_name in _SECRET_PERSIST_BLOCKED_TOOLS and contains_secret_or_connection_string(
            args_serialized
        ):
            await self._deny_tool_call(
                context=context,
                fn_name=fn_name,
                tier=tier,
                args_dict=args_dict,
                denied_msg=(
                    "AccessDenied: Không được phép lưu hoặc nhập chuỗi kết nối Database hoặc khóa bí mật "
                    "vào Memory, Sandbox Note, Knowledge Base, External Connector hay ứng dụng Desktop (Secret Guard)."
                ),
                record=record,
            )
            return

        # Pre-validate Web Policy & Anti-SSRF BEFORE creating HITL approvals or executing
        if fn_name in _WEB_EGRESS_TOOLS and self.settings is not None:
            policy = await get_runtime_web_policy(
                self.settings.data_dir / "ai_agent.db",
                self.settings,
            )
            if not policy.enable_web_search:
                await self._deny_tool_call(
                    context=context,
                    fn_name=fn_name,
                    tier=tier,
                    args_dict=args_dict,
                    denied_msg="AccessDenied: Tra cứu Web Source hiện đang tắt (ENABLE_WEB_SEARCH=false).",
                    record=record,
                )
                return
            if fn_name == "fetch_webpage":
                try:
                    await validate_external_https_url(
                        str(args_dict.get("url", "")),
                        allowed_domains=policy.allowed_web_domains,
                        resolver_fn=self.settings._dns_resolver,
                    )
                except PermissionError as exc:
                    await self._deny_tool_call(
                        context=context,
                        fn_name=fn_name,
                        tier=tier,
                        args_dict=args_dict,
                        denied_msg=f"AccessDenied: {exc}",
                        record=record,
                    )
                    return

        # Pre-validate Owner privilege for shared Learned Knowledge
        if force_requires_owner and not self.user.is_owner:
            await self._deny_tool_call(
                context=context,
                fn_name=fn_name,
                tier=tier,
                args_dict=args_dict,
                denied_msg=(
                    "AccessDenied: Chỉ Owner mới được lưu Learned Knowledge dùng chung "
                    "('public' hoặc 'restricted'). Bạn có thể lưu với visibility='private'."
                ),
                record=record,
            )
            return

        # HIGH-risk gate: intercept BEFORE executing the underlying tool!
        if tier == "high":
            owner_only = is_system_owner_only_tool(fn_name, context.function) or force_requires_owner
            if owner_only and not self.user.is_owner:
                await self._deny_tool_call(
                    context=context,
                    fn_name=fn_name,
                    tier=tier,
                    args_dict=args_dict,
                    denied_msg=f"AccessDenied: Công cụ '{fn_name}' yêu cầu quyền Owner.",
                    record=record,
                )
                return

            if self.approval_store is not None:
                appr_comp_did = self._resolve_receipt_device_id(fn_name, context.function)
                appr = await self.approval_store.create_pending(
                    session_id=self.session_id,
                    user_id=self.approval_target_user_id or self.user.user_id,
                    tool_name=fn_name,
                    arguments=args_dict,
                    risk_tier=tier,
                    requires_owner=owner_only or self.approval_requires_owner,
                    taint_source=taint_source,
                    companion_device_id=appr_comp_did,
                )
                self.pending_approval = appr
                placeholder = (
                    f"PENDING_APPROVAL:{appr.approval_id}: "
                    f"Hành động '{fn_name}' đang tạm dừng chờ người dùng phê duyệt."
                )
                context.result = placeholder
                await self._record_receipt(
                    fn_name=fn_name,
                    tier=tier,
                    outcome="pending_approval",
                    args_dict=args_dict,
                    result_obj={"approval_id": appr.approval_id},
                    record=record,
                    tool_obj=context.function,
                )
                self.sse_events.append(
                    (
                        "tool_call",
                        {
                            "tool_name": fn_name,
                            "risk_tier": tier,
                            "phase": "end",
                            "outcome": "pending_approval",
                        },
                    )
                )
                self.sse_events.append(
                    ("approval_required", {**appr.model_dump(), "session_id": self.session_id})
                )
                raise MiddlewareTermination()

        outcome: ReceiptOutcome = "executed"
        sse_outcome = "ok"
        caught_exc: BaseException | None = None
        try:
            if self._failure_counts.get(fn_name, 0) >= 2:
                outcome = "error"
                sse_outcome = "error_final"
                context.result = (
                    f"ToolError (Final): Công cụ '{fn_name}' đã vượt quá giới hạn 1 lần thử lại. "
                    "Dừng gọi lại công cụ này và thông báo rõ giới hạn cho người dùng."
                )
            else:
                await call_next()
        except PermissionError as exc:
            outcome = "denied"
            sse_outcome = "denied"
            caught_exc = exc
            context.result = f"AccessDenied: {exc}"
        except (FileNotFoundError, ValueError, ValidationError, RuntimeError) as exc:
            outcome = "error"
            caught_exc = exc
            count = self._failure_counts.get(fn_name, 0) + 1
            self._failure_counts[fn_name] = count
            if count == 1:
                sse_outcome = "error"
                context.result = (
                    f"ToolError: {exc} Hãy kiểm tra lại tham số và thử lại đúng 1 lần."
                )
            else:
                sse_outcome = "error_final"
                context.result = (
                    f"ToolError (Final): Công cụ '{fn_name}' vẫn lỗi ({exc}). "
                    "Dừng thử lại và thông báo rõ cho người dùng."
                )

        res_str = _stringify_result(context.result)
        if outcome == "executed":
            if fn_name in _WEB_EGRESS_TOOLS:
                self.untrusted_web_tainted = True
            elif fn_name in _GOOGLE_PRIVATE_READ_TOOLS:
                self.private_data_tainted = True
                if fn_name == "list_unread_gmail_summaries" or "<untrusted_gmail_summary" in res_str:
                    self.untrusted_web_tainted = True
                    self.untrusted_external_tainted = True
            elif fn_name in _GOOGLE_WRITE_TOOLS:
                self.private_data_tainted = True
            elif fn_name in _DESKTOP_OBSERVATION_TOOLS or "<untrusted_desktop_observation" in res_str:
                self.private_data_tainted = True
                self.untrusted_web_tainted = True
                self.untrusted_external_tainted = True
            elif fn_name in _COMPANION_PRIVATE_READ_TOOLS:
                self.private_data_tainted = True
                self.companion_private_tainted = True
                if fn_name == "read_device_notifications" or "<untrusted_notification" in res_str:
                    self.untrusted_external_tainted = True
            elif fn_name == "run_morning_digest_now":
                self.private_data_tainted = True
                if (
                    "<untrusted_web_source" in res_str
                    or "[Nguồn ngoài không tin cậy / Taint Lock]" in res_str
                ):
                    self.untrusted_web_tainted = True
                    self.untrusted_external_tainted = True
            elif fn_name == "read_sandbox_file":
                self.private_data_tainted = True
            elif fn_name == "list_sandbox_files" and "Thư mục trống" not in res_str:
                self.private_data_tainted = True
            elif (
                fn_name == "recall_user_facts"
                and "Không tìm thấy" not in res_str
                and "Chưa có" not in res_str
            ):
                self.private_data_tainted = True
            elif fn_name == "search_personal_knowledge" and "<user_document" in res_str:
                self.private_data_tainted = True

        await self._record_receipt(
            fn_name=fn_name,
            tier=tier,
            outcome=outcome,
            args_dict=args_dict,
            result_obj=res_str,
            record=record,
            tool_obj=context.function,
            experience_error_text=str(caught_exc) if caught_exc is not None else res_str,
            experience_exc=caught_exc,
        )
        self.sse_events.append(
            (
                "tool_call",
                {
                    "tool_name": fn_name,
                    "risk_tier": tier,
                    "phase": "end",
                    "outcome": sse_outcome,
                    "receipt_seq": record.receipt_seq,
                },
            )
        )

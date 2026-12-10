from __future__ import annotations

import json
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
from app.core.telemetry import TurnTelemetry
from app.memory.db import connect_db, run_db
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger, ReceiptOutcome
from app.tools.sandbox import resolve_user_sandbox_path

RiskTier = Literal["low", "medium", "high"]
APPROVAL_TTL_MINUTES = 15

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
    "write_personal_note": "medium",
    "manage_todo_task": "medium",
    "remember_user_fact": "medium",
    "forget_user_fact": "medium",
    "delete_sandbox_file": "high",
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def get_tool_risk_tier(tool_name: str, tool_obj: Any = None) -> RiskTier:
    extra = getattr(tool_obj, "additional_properties", None)
    if isinstance(extra, dict) and extra.get("risk_tier") in ("low", "medium", "high"):
        return extra["risk_tier"]
    return TOOL_RISK_TIERS.get(tool_name, "high")


def is_system_owner_only_tool(tool_name: str, tool_obj: Any = None) -> bool:
    extra = getattr(tool_obj, "additional_properties", None)
    if isinstance(extra, dict) and extra.get("source") == "mcp":
        return True
    if tool_name.startswith("mcp_"):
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

    async def create_pending(
        self,
        *,
        session_id: str,
        user_id: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        risk_tier: RiskTier,
        requires_owner: bool,
        expires_at_override: str | None = None,
    ) -> ApprovalRequestDTO:
        now = _utc_now()
        created_iso = _to_iso(now)
        expires_iso = expires_at_override or _to_iso(now + timedelta(minutes=self.ttl_minutes))
        approval_id = f"appr_{uuid4().hex[:8]}"
        args_dict = dict(arguments)
        args_json = json.dumps(args_dict, ensure_ascii=False)

        def _insert() -> None:
            with connect_db(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO pending_approvals (
                        approval_id, session_id, user_id, tool_name, arguments_json,
                        risk_tier, requires_owner, status, created_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        approval_id,
                        session_id,
                        user_id,
                        tool_name,
                        args_json,
                        risk_tier,
                        1 if requires_owner else 0,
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
    """Enforces 3-tier HITL risk gating, 1-retry self-healing, and Ed25519 receipt signing."""

    def __init__(
        self,
        *,
        user: Principal | None = None,
        session_id: str = "",
        sandbox_dir: Path | None = None,
        ledger: ReceiptLedger | None = None,
        approval_store: ApprovalStore | None = None,
        telemetry: TurnTelemetry | None = None,
    ) -> None:
        self.user = user or Principal.from_user_id("owner")
        self.session_id = session_id
        self.sandbox_dir = sandbox_dir
        self.ledger = ledger
        self.approval_store = approval_store
        self.telemetry = telemetry
        self.calls: list[ToolCallDTO] = []
        self.sse_events: list[tuple[str, dict[str, Any]]] = []
        self.pending_approval: ApprovalRequestDTO | None = None
        self._failure_counts: dict[str, int] = {}

    async def _record_receipt(
        self,
        *,
        fn_name: str,
        tier: RiskTier,
        outcome: ReceiptOutcome,
        args_dict: dict[str, Any],
        result_obj: Any,
        record: ToolCallDTO,
    ) -> None:
        if self.telemetry is not None:
            self.telemetry.record_tool(outcome)
        if self.ledger is not None:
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
            )
            record.receipt_seq = int(rec["sequence"])

    async def process(
        self,
        context: FunctionInvocationContext,
        call_next: Callable[[], Awaitable[None]],
    ) -> None:
        fn_name = context.function.name
        tier = get_tool_risk_tier(fn_name, context.function)
        args_dict = _normalize_args(context.arguments)
        record = ToolCallDTO(tool_name=fn_name, risk_tier=tier)
        self.calls.append(record)
        self.sse_events.append(
            ("tool_call", {"tool_name": fn_name, "risk_tier": tier, "phase": "start"})
        )

        # Pre-validate sandbox boundary BEFORE entering FunctionTool.invoke() or creating HITL approvals
        if self.sandbox_dir is not None and fn_name in _SANDBOX_PATH_ARG_BY_TOOL:
            arg_key = _SANDBOX_PATH_ARG_BY_TOOL[fn_name]
            default_rel = "." if fn_name == "list_sandbox_files" else ""
            raw_rel = str(args_dict.get(arg_key, default_rel))
            try:
                resolve_user_sandbox_path(self.sandbox_dir, self.user.user_id, raw_rel)
            except PermissionError as exc:
                denied_msg = f"AccessDenied: {exc}"
                context.result = denied_msg
                await self._record_receipt(
                    fn_name=fn_name,
                    tier=tier,
                    outcome="denied",
                    args_dict=args_dict,
                    result_obj=denied_msg,
                    record=record,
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
                return

        # HIGH-risk gate: intercept BEFORE executing the underlying tool!
        if tier == "high":
            owner_only = is_system_owner_only_tool(fn_name, context.function)
            if owner_only and not self.user.is_owner:
                denied_msg = f"AccessDenied: Công cụ '{fn_name}' yêu cầu quyền Owner."
                context.result = denied_msg
                await self._record_receipt(
                    fn_name=fn_name,
                    tier=tier,
                    outcome="denied",
                    args_dict=args_dict,
                    result_obj=denied_msg,
                    record=record,
                )
                self.sse_events.append(
                    ("tool_call", {"tool_name": fn_name, "risk_tier": tier, "phase": "end", "outcome": "denied"})
                )
                return

            if self.approval_store is not None:
                appr = await self.approval_store.create_pending(
                    session_id=self.session_id,
                    user_id=self.user.user_id,
                    tool_name=fn_name,
                    arguments=args_dict,
                    risk_tier=tier,
                    requires_owner=owner_only,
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
            context.result = f"AccessDenied: {exc}"
        except (FileNotFoundError, ValueError, ValidationError, RuntimeError) as exc:
            outcome = "error"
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

        await self._record_receipt(
            fn_name=fn_name,
            tier=tier,
            outcome=outcome,
            args_dict=args_dict,
            result_obj=_stringify_result(context.result),
            record=record,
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

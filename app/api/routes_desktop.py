from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import (
    get_approval_store,
    get_desktop_client,
    get_desktop_store,
    get_receipt_ledger,
    require_owner,
)
from app.desktop.guards import (
    CURATED_ACTION_TOOLS,
    CURATED_DESKTOP_TOOLS,
    CURATED_OBSERVATION_TOOLS,
    is_direct_desktop_owner,
    sanitize_desktop_text,
)
from app.desktop.mcp_client import AgentDesktopMCPClient
from app.desktop.store import (
    MAX_BINARY_PATH_CHARS,
    DesktopConfigStore,
    normalize_allowed_apps,
    validate_binary_path,
)
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger
from app.security.risk_gate import ApprovalStore
from app.security.secret_guard import redact_inline_secrets

router = APIRouter(prefix="/api/v1/owner/desktop", tags=["desktop-automation"])


def _require_direct_desktop_owner(
    owner: Principal = Depends(require_owner),
) -> Principal:
    if not is_direct_desktop_owner(owner):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct Owner privilege required for desktop automation",
        )
    return owner


class OwnerDesktopConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    allowed_apps: list[str] | None = None
    binary_path: str | None = Field(default=None, max_length=MAX_BINARY_PATH_CHARS)


class OwnerDesktopKillSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="owner_console_kill_switch", max_length=200)


async def _build_status_payload(
    desktop_client: AgentDesktopMCPClient,
) -> dict[str, Any]:
    rt = await desktop_client.get_runtime_status()
    raw_err = rt.get("binary_error")
    safe_err = sanitize_desktop_text(str(raw_err)) if raw_err else None
    raw_driver_err = rt.get("driver_error")
    safe_driver_err = sanitize_desktop_text(str(raw_driver_err)) if raw_driver_err else None
    return {
        "enabled": bool(rt.get("enabled", False)),
        "binary_path": str(rt.get("binary_path") or ""),
        "binary_configured": str(rt.get("binary_configured") or "agent-desktop"),
        "binary_resolved": rt.get("binary_resolved"),
        "binary_available": bool(rt.get("binary_available", False)),
        "binary_error": safe_err,
        "driver_healthy": rt.get("driver_healthy"),
        "driver_error": safe_driver_err,
        "last_probed_at": rt.get("last_probed_at"),
        "session_name": str(rt.get("session_name") or ""),
        "process_running": bool(rt.get("process_running", False)),
        "process_pid": rt.get("process_pid"),
        "allowed_apps": list(rt.get("allowed_apps") or []),
        "curated_observation_tools": list(
            rt.get("curated_observation_tools") or CURATED_OBSERVATION_TOOLS
        ),
        "curated_action_tools": list(
            rt.get("curated_action_tools") or CURATED_ACTION_TOOLS
        ),
        "observation_risk_tier": "low",
        "action_risk_tier": "high",
        "owner_only": True,
        "taint_lock": True,
        "last_kill_switch_at": str(rt.get("last_kill_switch_at") or ""),
        "updated_at": str(rt.get("updated_at") or ""),
        "updated_by": str(rt.get("updated_by") or ""),
    }


@router.get("/status")
async def get_desktop_automation_status(
    _owner: Principal = Depends(_require_direct_desktop_owner),
    desktop_client: AgentDesktopMCPClient = Depends(get_desktop_client),
) -> dict[str, Any]:
    return await _build_status_payload(desktop_client)


@router.put("/config")
async def update_desktop_automation_config(
    req: OwnerDesktopConfigRequest,
    owner: Principal = Depends(_require_direct_desktop_owner),
    desktop_store: DesktopConfigStore = Depends(get_desktop_store),
    desktop_client: AgentDesktopMCPClient = Depends(get_desktop_client),
    approval_store: ApprovalStore = Depends(get_approval_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    prev_cfg = await desktop_store.get_config()
    try:
        clean_apps = (
            normalize_allowed_apps(req.allowed_apps)
            if req.allowed_apps is not None
            else None
        )
        clean_binary = (
            validate_binary_path(req.binary_path)
            if req.binary_path is not None
            else None
        )
        updated = await desktop_store.update_config(
            enabled=req.enabled,
            allowed_apps=clean_apps,
            binary_path=clean_binary,
            updated_by=owner.user_id,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    binary_changed = updated.binary_path != prev_cfg.binary_path
    if binary_changed:
        desktop_client.clear_probe_cache()
    if not updated.enabled or binary_changed:
        await desktop_client.aclose()

    cancelled_approvals = 0
    if not updated.enabled:
        cancelled_approvals = await approval_store.cancel_pending_for_tools(
            CURATED_DESKTOP_TOOLS,
            reason="Desktop automation disabled by Owner configuration",
        )

    payload = await _build_status_payload(desktop_client)
    payload["cancelled_approvals"] = cancelled_approvals
    safe_apps = [redact_inline_secrets(app) for app in updated.allowed_apps]
    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="update_desktop_automation_config",
        risk_tier="high" if updated.enabled else "medium",
        outcome="executed",
        args_obj={
            "enabled": updated.enabled,
            "allowed_apps": safe_apps,
            "has_custom_binary_path": bool(updated.binary_path),
        },
        result_obj={
            "enabled": payload["enabled"],
            "allowed_apps": safe_apps,
            "binary_available": payload["binary_available"],
            "process_running": payload["process_running"],
            "cancelled_approvals": cancelled_approvals,
        },
        metadata={
            "action": "update_desktop_automation_config",
            "enabled": updated.enabled,
            "allowed_apps_count": len(safe_apps),
            "cancelled_approvals": cancelled_approvals,
        },
    )
    return payload


@router.post("/test")
async def test_desktop_automation_connectivity(
    _owner: Principal = Depends(_require_direct_desktop_owner),
    desktop_client: AgentDesktopMCPClient = Depends(get_desktop_client),
) -> dict[str, Any]:
    probe = await desktop_client.probe_status()
    binary_available = bool(probe.get("binary_available", False))
    driver_healthy = bool(probe.get("driver_healthy", False))
    ok = binary_available and driver_healthy
    raw_err = probe.get("error")
    safe_err = sanitize_desktop_text(str(raw_err)) if raw_err else None
    detail = (
        "agent-desktop và OS accessibility driver hoạt động bình thường."
        if ok
        else (safe_err or "Không thể kết nối tới agent-desktop.")
    )
    return {
        "ok": ok,
        "enabled": bool(probe.get("enabled", False)),
        "binary_configured": str(probe.get("binary_configured") or "agent-desktop"),
        "binary_available": binary_available,
        "binary_resolved": probe.get("binary_resolved"),
        "driver_healthy": driver_healthy,
        "driver_status": probe.get("status"),
        "detail": detail,
        "error": safe_err,
        "process_running": bool(probe.get("process_running", False)),
        "process_pid": probe.get("process_pid"),
    }


@router.post("/kill-switch")
async def trigger_desktop_kill_switch(
    req: OwnerDesktopKillSwitchRequest | None = None,
    owner: Principal = Depends(_require_direct_desktop_owner),
    desktop_client: AgentDesktopMCPClient = Depends(get_desktop_client),
) -> dict[str, Any]:
    body = req or OwnerDesktopKillSwitchRequest()
    reason = body.reason.strip() or "owner_console_kill_switch"
    kill_res = await desktop_client.kill_switch(
        actor_user_id=owner.user_id,
        reason=reason,
    )
    runtime = await _build_status_payload(desktop_client)
    was_running = bool(kill_res.get("was_running", False))
    return {
        "ok": True,
        "message": (
            "Đã kích hoạt Kill Switch: dừng ngay tiến trình agent-desktop MCP và tắt điều khiển máy tính."
            if was_running
            else "Đã kích hoạt Kill Switch: điều khiển máy tính đã chuyển về trạng thái tắt."
        ),
        "was_running": was_running,
        "terminated_pid": kill_res.get("terminated_pid"),
        "cancelled_approvals": int(kill_res.get("cancelled_approvals", 0)),
        "last_kill_switch_at": str(kill_res.get("last_kill_switch_at") or ""),
        "receipt_hash": kill_res.get("receipt_hash"),
        "status": runtime,
    }

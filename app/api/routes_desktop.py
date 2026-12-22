from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import (
    get_approval_store,
    get_desktop_node_hub,
    get_desktop_node_store,
    get_desktop_store,
    get_receipt_ledger,
    get_settings,
    require_owner,
)
from app.core.config import Settings
from app.desktop.guards import (
    CURATED_ACTION_TOOLS,
    CURATED_DESKTOP_TOOLS,
    CURATED_OBSERVATION_TOOLS,
    is_direct_desktop_owner,
    sanitize_desktop_text,
)
from app.desktop.node_hub import DesktopNodeHub
from app.desktop.node_store import (
    DEFAULT_PAIRING_TTL_SECONDS,
    DesktopNodeRecord,
    DesktopNodeStore,
    validate_desktop_node_id,
)
from app.desktop.store import (
    MAX_BINARY_PATH_CHARS,
    DesktopConfigStore,
    normalize_allowed_apps,
    validate_binary_path,
)
from app.security.access_policy import Principal
from app.security.qr_svg import resolve_pairing_base_url
from app.security.receipts import ReceiptLedger
from app.security.risk_gate import ApprovalStore
from app.security.secret_guard import redact_inline_secrets

router = APIRouter(prefix="/api/v1/owner/desktop", tags=["desktop-automation"])

INSTALL_AGENT_DESKTOP_COMMAND = "python scripts/install_agent_desktop.py"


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


class OwnerDesktopPairingCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_name: str = Field(default="", max_length=120)
    ttl_seconds: int = Field(default=DEFAULT_PAIRING_TTL_SECONDS, ge=60, le=1800)


class OwnerDesktopKillSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="owner_console_kill_switch", max_length=200)
    node_id: str | None = Field(default=None, max_length=64)


class OwnerDesktopTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str | None = Field(default=None, max_length=64)


def _build_pair_command(server_url: str, code: str, node_name: str) -> str:
    base = f"python -m desktop_node --server {server_url} --pair-code {code}"
    if node_name:
        safe_name = (
            node_name.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("$", "")
            .replace("`", "")
        )
        base = f'{base} --name "{safe_name}"'
    return f"{base} --install-binary"


def _serialize_node_for_owner(
    record: DesktopNodeRecord,
    desktop_hub: DesktopNodeHub,
) -> dict[str, Any]:
    conn = desktop_hub.get_connection(record.node_id)
    online = bool(conn is not None and record.status == "active")
    binary_available = (
        bool(conn.binary_available or record.binary_available)
        if online and conn is not None
        else bool(record.binary_available)
    )
    driver_healthy = (
        conn.driver_healthy
        if (online and conn is not None and conn.driver_healthy is not None)
        else record.driver_healthy
    )
    raw_err = (
        conn.driver_error
        if (online and conn is not None and conn.driver_error)
        else record.driver_error
    )
    safe_err = sanitize_desktop_text(str(raw_err)) if raw_err else None
    return {
        "node_id": record.node_id,
        "owner_user_id": record.owner_user_id,
        "name": (conn.name if online and conn is not None and conn.name else record.name),
        "hostname": (
            conn.hostname if online and conn is not None and conn.hostname else record.hostname
        ),
        "platform": (
            conn.platform if online and conn is not None and conn.platform else record.platform
        ),
        "status": record.status,
        "online": online,
        "binary_available": binary_available,
        "driver_healthy": driver_healthy,
        "driver_error": safe_err,
        "last_seen_at": record.last_seen_at,
        "created_at": record.created_at,
        "revoked_at": record.revoked_at,
    }


async def _list_nodes_payload(
    node_store: DesktopNodeStore,
    desktop_hub: DesktopNodeHub,
) -> dict[str, Any]:
    records = await node_store.list_nodes()
    nodes = [_serialize_node_for_owner(rec, desktop_hub) for rec in records]
    paired_count = sum(1 for rec in records if rec.status == "active")
    online_count = sum(1 for item in nodes if item["online"])
    return {
        "nodes": nodes,
        "online_count": online_count,
        "paired_count": paired_count,
    }


async def _probe_node_payload(
    desktop_hub: DesktopNodeHub,
    *,
    node_id: str | None = None,
) -> dict[str, Any]:
    probe = await desktop_hub.probe_node(node_id=node_id)
    binary_available = bool(probe.get("binary_available", False))
    driver_healthy = bool(probe.get("driver_healthy", False))
    ok = bool(probe.get("ok", binary_available and driver_healthy))
    raw_err = probe.get("error")
    safe_err = sanitize_desktop_text(str(raw_err)) if raw_err else None
    detail = (
        "Desktop Node, agent-desktop và OS accessibility driver hoạt động bình thường."
        if ok
        else (safe_err or "Không thể kết nối tới Desktop Node.")
    )
    return {
        "ok": ok,
        "enabled": bool(probe.get("enabled", False)),
        "online": bool(probe.get("online", False)),
        "node_id": probe.get("node_id"),
        "node_name": probe.get("node_name"),
        "hostname": probe.get("hostname"),
        "platform": probe.get("platform"),
        "binary_configured": str(probe.get("binary_configured") or "agent-desktop"),
        "binary_available": binary_available,
        "binary_resolved": probe.get("binary_resolved"),
        "driver_healthy": driver_healthy,
        "driver_error": safe_err,
        "driver_status": probe.get("status"),
        "detail": detail,
        "error": safe_err,
        "process_running": bool(probe.get("process_running", False)),
        "process_pid": probe.get("process_pid"),
    }


async def _build_status_payload(
    desktop_hub: DesktopNodeHub,
) -> dict[str, Any]:
    rt = await desktop_hub.get_runtime_status()
    nodes_summary = await _list_nodes_payload(desktop_hub.node_store, desktop_hub)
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
        "online_node_count": int(nodes_summary["online_count"]),
        "paired_node_count": int(nodes_summary["paired_count"]),
        "online_node_ids": list(rt.get("online_node_ids") or []),
        "nodes": nodes_summary["nodes"],
    }


@router.get("/status")
async def get_desktop_automation_status(
    _owner: Principal = Depends(_require_direct_desktop_owner),
    desktop_hub: DesktopNodeHub = Depends(get_desktop_node_hub),
) -> dict[str, Any]:
    return await _build_status_payload(desktop_hub)


@router.get("/nodes")
async def list_desktop_nodes(
    _owner: Principal = Depends(_require_direct_desktop_owner),
    node_store: DesktopNodeStore = Depends(get_desktop_node_store),
    desktop_hub: DesktopNodeHub = Depends(get_desktop_node_hub),
) -> dict[str, Any]:
    return await _list_nodes_payload(node_store, desktop_hub)


@router.post("/nodes/pairing-code")
async def create_desktop_node_pairing_code(
    request: Request,
    req: OwnerDesktopPairingCodeRequest | None = None,
    owner: Principal = Depends(_require_direct_desktop_owner),
    settings: Settings = Depends(get_settings),
    node_store: DesktopNodeStore = Depends(get_desktop_node_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    body = req or OwnerDesktopPairingCodeRequest()
    try:
        raw_code, expires_at, clean_name = await node_store.create_pairing_code(
            owner.user_id,
            node_name=body.node_name,
            ttl_seconds=body.ttl_seconds,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    server_url = resolve_pairing_base_url(request, settings)
    pair_command = _build_pair_command(server_url, raw_code, clean_name)
    safe_name = redact_inline_secrets(clean_name)

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="create_desktop_node_pairing_code",
        risk_tier="high",
        outcome="executed",
        args_obj={
            "node_name": safe_name,
            "ttl_seconds": body.ttl_seconds,
        },
        result_obj={
            "expires_at": expires_at,
            "node_name": safe_name,
            "ttl_seconds": body.ttl_seconds,
        },
        metadata={
            "action": "create_desktop_node_pairing_code",
            "expires_at": expires_at,
            "ttl_seconds": body.ttl_seconds,
        },
    )
    return {
        "code": raw_code,
        "expires_at": expires_at,
        "node_name": clean_name,
        "install_command": INSTALL_AGENT_DESKTOP_COMMAND,
        "pair_command": pair_command,
    }


@router.put("/config")
async def update_desktop_automation_config(
    req: OwnerDesktopConfigRequest,
    owner: Principal = Depends(_require_direct_desktop_owner),
    desktop_store: DesktopConfigStore = Depends(get_desktop_store),
    desktop_hub: DesktopNodeHub = Depends(get_desktop_node_hub),
    approval_store: ApprovalStore = Depends(get_approval_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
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

    cancelled_approvals = 0
    if not updated.enabled:
        desktop_hub.abort_inflight_calls(reason="Desktop automation disabled by Owner configuration")
        cancelled_approvals = await approval_store.cancel_pending_for_tools(
            CURATED_DESKTOP_TOOLS,
            reason="Desktop automation disabled by Owner configuration",
        )

    payload = await _build_status_payload(desktop_hub)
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
            "online_node_count": payload["online_node_count"],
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
    req: OwnerDesktopTestRequest | None = None,
    _owner: Principal = Depends(_require_direct_desktop_owner),
    desktop_hub: DesktopNodeHub = Depends(get_desktop_node_hub),
) -> dict[str, Any]:
    target_node = req.node_id if req is not None else None
    return await _probe_node_payload(desktop_hub, node_id=target_node)


@router.post("/nodes/{node_id}/test")
async def test_specific_desktop_node(
    node_id: str,
    _owner: Principal = Depends(_require_direct_desktop_owner),
    node_store: DesktopNodeStore = Depends(get_desktop_node_store),
    desktop_hub: DesktopNodeHub = Depends(get_desktop_node_hub),
) -> dict[str, Any]:
    try:
        clean_id = validate_desktop_node_id(node_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    record = await node_store.get_node(clean_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Desktop Node '{clean_id}' not found",
        )
    return await _probe_node_payload(desktop_hub, node_id=clean_id)


@router.delete("/nodes/{node_id}")
async def revoke_desktop_node(
    node_id: str,
    owner: Principal = Depends(_require_direct_desktop_owner),
    desktop_hub: DesktopNodeHub = Depends(get_desktop_node_hub),
) -> dict[str, Any]:
    try:
        res = await desktop_hub.revoke_and_disconnect(
            node_id,
            actor_user_id=owner.user_id,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    runtime = await _build_status_payload(desktop_hub)
    return {
        "ok": True,
        "revoked": True,
        "node_id": res["node_id"],
        "was_connected": bool(res.get("was_connected", False)),
        "cancelled_approvals": int(res.get("cancelled_approvals", 0)),
        "receipt_hash": res.get("receipt_hash"),
        "node": res.get("node"),
        "status": runtime,
    }


@router.post("/kill-switch")
async def trigger_desktop_kill_switch(
    req: OwnerDesktopKillSwitchRequest | None = None,
    owner: Principal = Depends(_require_direct_desktop_owner),
    desktop_hub: DesktopNodeHub = Depends(get_desktop_node_hub),
) -> dict[str, Any]:
    body = req or OwnerDesktopKillSwitchRequest()
    reason = body.reason.strip() or "owner_console_kill_switch"
    try:
        kill_res = await desktop_hub.kill_switch(
            actor_user_id=owner.user_id,
            node_id=body.node_id,
            reason=reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    runtime = await _build_status_payload(desktop_hub)
    scope = str(kill_res.get("scope") or "global")
    was_running = bool(kill_res.get("was_running", False))
    disconnected_nodes = list(kill_res.get("disconnected_nodes") or [])
    target_id = kill_res.get("node_id")
    if scope == "node" and target_id:
        message = (
            f"Đã kích hoạt Kill Switch cho Desktop Node '{target_id}': gửi lệnh ngắt khẩn cấp và đóng kết nối."
            if was_running
            else f"Đã kích hoạt Kill Switch cho Desktop Node '{target_id}' (hiện đang ngoại tuyến)."
        )
    else:
        message = (
            "Đã kích hoạt Kill Switch: gửi lệnh ngắt khẩn cấp và đóng kết nối Desktop Node."
            if was_running
            else "Đã kích hoạt Kill Switch: điều khiển máy tính đã chuyển về trạng thái tắt."
        )
    return {
        "ok": True,
        "scope": scope,
        "node_id": target_id,
        "disconnected_nodes": disconnected_nodes,
        "message": message,
        "was_running": was_running,
        "terminated_pid": kill_res.get("terminated_pid"),
        "cancelled_approvals": int(kill_res.get("cancelled_approvals", 0)),
        "last_kill_switch_at": str(kill_res.get("last_kill_switch_at") or ""),
        "receipt_hash": kill_res.get("receipt_hash"),
        "status": runtime,
    }

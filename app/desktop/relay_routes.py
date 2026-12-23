from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import (
    _extract_bearer_token,
    get_approval_store,
    get_desktop_node_hub,
    get_desktop_node_store,
    get_desktop_store,
    get_receipt_ledger,
    get_settings,
)
from app.desktop.guards import sanitize_desktop_text
from app.desktop.node_hub import DesktopNodeHub
from app.desktop.node_store import _UNSET, DesktopNodeStore, PairingCodeError
from app.desktop.store import _utc_now_iso
from app.security.access_policy import OWNER_USER_ID
from app.security.receipts import ReceiptLedger

router = APIRouter(prefix="/api/v1/desktop-node", tags=["desktop-node-relay"])
MAX_WS_FRAME_CHARS = 8_388_608


async def _apply_node_health_frame(
    node_id: str,
    frame: dict[str, Any],
    *,
    now_iso: str,
    node_store: DesktopNodeStore,
    hub: DesktopNodeHub,
    include_identity: bool = False,
) -> None:
    kwargs: dict[str, Any] = {"last_seen_at": now_iso}
    if include_identity:
        if isinstance(frame.get("name"), str) and frame["name"].strip():
            kwargs["name"] = frame["name"].strip()
        if isinstance(frame.get("hostname"), str) and frame["hostname"].strip():
            kwargs["hostname"] = frame["hostname"].strip()
        if isinstance(frame.get("platform"), str) and frame["platform"].strip():
            kwargs["platform"] = frame["platform"].strip()
    if "binary_available" in frame:
        kwargs["binary_available"] = bool(frame["binary_available"])
    if "driver_healthy" in frame:
        kwargs["driver_healthy"] = (
            None if frame["driver_healthy"] is None else bool(frame["driver_healthy"])
        )
    if "driver_error" in frame:
        kwargs["driver_error"] = frame["driver_error"]

    try:
        updated = await node_store.update_node_health(node_id, **kwargs)
    except ValueError:
        updated = None

    raw_pid = frame.get("process_pid")
    clean_pid = raw_pid if (not isinstance(raw_pid, bool) and isinstance(raw_pid, int)) else _UNSET
    hub.update_connection_metadata(
        node_id,
        name=updated.name if (include_identity and updated) else None,
        hostname=updated.hostname if (include_identity and updated) else None,
        platform=updated.platform if (include_identity and updated) else None,
        binary_available=kwargs.get("binary_available", _UNSET),
        driver_healthy=kwargs.get("driver_healthy", _UNSET),
        driver_error=kwargs.get("driver_error", _UNSET),
        process_running=(
            bool(frame["process_running"]) if "process_running" in frame else _UNSET
        ),
        process_pid=clean_pid,
    )


class DesktopNodePairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=4, max_length=256)
    name: str = Field(default="", max_length=120)
    hostname: str = Field(default="", max_length=120)
    platform: str = Field(default="", max_length=64)


@router.post("/pair")
async def pair_desktop_node(
    req: DesktopNodePairRequest,
    node_store: DesktopNodeStore = Depends(get_desktop_node_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    safe_name = sanitize_desktop_text(req.name.strip())[:120]
    safe_hostname = sanitize_desktop_text(req.hostname.strip())[:120]
    safe_platform = sanitize_desktop_text(req.platform.strip())[:64]

    try:
        record, raw_token = await node_store.exchange_pairing_code(
            req.code,
            name=req.name,
            hostname=req.hostname,
            platform=req.platform,
        )
    except PairingCodeError as exc:
        await ledger.append_receipt(
            receipt_type="owner.admin.v1",
            user_id=OWNER_USER_ID,
            session_id="desktop-node-pair",
            tool_name="pair_desktop_node",
            risk_tier="high",
            outcome="denied",
            args_obj={
                "name": safe_name,
                "hostname": safe_hostname,
                "platform": safe_platform,
            },
            result_obj=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=OWNER_USER_ID,
        session_id="desktop-node-pair",
        tool_name="pair_desktop_node",
        risk_tier="high",
        outcome="executed",
        device_id=record.node_id,
        args_obj={
            "name": record.name,
            "hostname": record.hostname,
            "platform": record.platform,
        },
        result_obj={
            "node_id": record.node_id,
            "name": record.name,
            "status": record.status,
        },
    )
    return {
        "node_id": record.node_id,
        "node_token": raw_token,
        "name": record.name,
        "ws_path": "/api/v1/desktop-node/ws",
    }


@router.websocket("/ws")
async def desktop_node_websocket(websocket: WebSocket) -> None:
    settings = get_settings(websocket)  # type: ignore[arg-type]
    desktop_store = get_desktop_store(websocket, settings)  # type: ignore[arg-type]
    node_store: DesktopNodeStore = get_desktop_node_store(websocket, settings)  # type: ignore[arg-type]
    ledger: ReceiptLedger = get_receipt_ledger(websocket, settings)  # type: ignore[arg-type]
    approval_store = get_approval_store(websocket, settings)  # type: ignore[arg-type]
    hub: DesktopNodeHub = get_desktop_node_hub(
        websocket,  # type: ignore[arg-type]
        settings,
        desktop_store,
        node_store,
        ledger,
        approval_store,
    )

    # Strictly require Authorization: Bearer <node_token> header (never query params) so tokens never leak in URL logs.
    provided_token = _extract_bearer_token(websocket.headers.get("authorization"))
    node = await node_store.authenticate_node_token(provided_token) if provided_token else None
    if node is None:
        await ledger.append_receipt(
            receipt_type="owner.admin.v1",
            user_id=OWNER_USER_ID,
            session_id="desktop-node-ws",
            tool_name="desktop_node_ws_connect",
            risk_tier="high",
            outcome="denied",
            args_obj={"has_bearer_header": bool(provided_token)},
            result_obj="Invalid, missing, or revoked Desktop Node token",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, missing, or revoked Desktop Node Bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    await websocket.accept()
    conn = await hub.register_connection(node, websocket)
    if conn is None:
        return
    await node_store.update_node_health(node.node_id, last_seen_at=_utc_now_iso())

    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            raw_text = message.get("text")
            if not isinstance(raw_text, str):
                # Ignore binary or non-text frames cleanly rather than crashing with KeyError.
                continue
            if len(raw_text) > MAX_WS_FRAME_CHARS:
                continue
            try:
                frame = json.loads(raw_text)
            except json.JSONDecodeError:
                continue
            if not isinstance(frame, dict):
                continue

            msg_type = str(frame.get("type") or "").strip()
            now_iso = _utc_now_iso()

            if msg_type == "hello":
                await _apply_node_health_frame(
                    node.node_id,
                    frame,
                    now_iso=now_iso,
                    node_store=node_store,
                    hub=hub,
                    include_identity=True,
                )
                await hub.send_frame(
                    conn,
                    {
                        "type": "hello_ack",
                        "node_id": node.node_id,
                        "enabled": await hub.is_enabled(),
                    },
                )
            elif msg_type in ("heartbeat", "ping"):
                await _apply_node_health_frame(
                    node.node_id,
                    frame,
                    now_iso=now_iso,
                    node_store=node_store,
                    hub=hub,
                    include_identity=False,
                )
                ack_frame = (
                    {"type": "pong"}
                    if msg_type == "ping"
                    else {"type": "heartbeat_ack", "node_id": node.node_id}
                )
                await hub.send_frame(conn, ack_frame)
            elif msg_type in ("tool_result", "probe_result"):
                await node_store.update_node_health(node.node_id, last_seen_at=now_iso)
                hub.resolve_response(node.node_id, frame)
            elif msg_type == "kill_ack":
                await node_store.update_node_health(node.node_id, last_seen_at=now_iso)
                break
    except WebSocketDisconnect:
        pass
    finally:
        hub.unregister_connection(node.node_id, websocket)

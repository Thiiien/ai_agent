from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect, status

from app.api.deps import (
    _extract_bearer_token,
    _LOOPBACK_HOSTS,
    _normalize_host_token,
    get_companion_hub,
    get_companion_store,
    get_current_user,
    get_receipt_ledger,
    get_settings,
    get_user_store,
    require_owner,
)
from app.api.schemas import CompanionDeviceRegisterRequest
from app.devices.hub import CompanionRealtimeHub
from app.devices.store import CompanionDeviceStore, validate_companion_device_id
from app.security.access_policy import OWNER_USER_ID, Principal
from app.security.receipts import ReceiptLedger
from app.security.user_store import UserStore

router = APIRouter(prefix="/api/v1", tags=["companion-devices"])


def _online_device_ids_from_app(app: Any) -> set[str]:
    hub = getattr(app.state, "companion_hub", None)
    if hub is not None and hasattr(hub, "online_device_ids"):
        return set(hub.online_device_ids())
    return set()


@router.post("/companion/devices/register")
async def register_companion_device(
    req: CompanionDeviceRegisterRequest,
    request: Request,
    user: Principal = Depends(get_current_user),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    clean_did = req.device_id.strip()
    if user.impersonated_by is not None:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=user.user_id,
            session_id="companion-http",
            tool_name="register_companion_device",
            risk_tier="high",
            outcome="denied",
            args_obj={"device_id": clean_did, "platform": req.platform},
            result_obj="X-Act-As-User impersonation is strictly prohibited for Companion Devices",
            impersonated_by=user.impersonated_by,
            device_id=clean_did,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="X-Act-As-User impersonation cannot register or modify a Companion Device",
        )

    online_ids = _online_device_ids_from_app(request.app)
    try:
        dto = await companion_store.register_or_update(
            user_id=user.user_id,
            device_id=clean_did,
            device_name=req.device_name,
            platform=req.platform,
            capabilities=req.capabilities,
            online_device_ids=online_ids,
        )
    except PermissionError as exc:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=user.user_id,
            session_id="companion-http",
            tool_name="register_companion_device",
            risk_tier="high",
            outcome="denied",
            args_obj={"device_id": clean_did, "platform": req.platform},
            result_obj=str(exc),
            device_id=clean_did,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    hub = getattr(request.app.state, "companion_hub", None)
    if hub is not None and hasattr(hub, "update_online_capabilities"):
        hub.update_online_capabilities(user.user_id, dto.device_id, dto.capabilities)

    await ledger.append_receipt(
        receipt_type="agent.tool_call.v1",
        user_id=user.user_id,
        session_id="companion-http",
        tool_name="register_companion_device",
        risk_tier="medium",
        outcome="executed",
        args_obj={
            "device_id": dto.device_id,
            "platform": dto.platform,
            "capabilities": dto.capabilities,
        },
        result_obj={"device_id": dto.device_id, "user_id": dto.user_id},
        device_id=dto.device_id,
    )
    payload = dto.model_dump()
    return {**payload, "device": payload}


@router.get("/companion/devices/mine")
async def list_my_companion_devices(
    request: Request,
    user: Principal = Depends(get_current_user),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    if user.impersonated_by is not None:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=user.user_id,
            session_id="companion-http",
            tool_name="list_my_companion_devices",
            risk_tier="high",
            outcome="denied",
            args_obj={"user_id": user.user_id},
            result_obj="X-Act-As-User impersonation cannot inspect personal Companion Devices",
            impersonated_by=user.impersonated_by,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="X-Act-As-User impersonation cannot access personal Companion Devices",
        )

    online_ids = _online_device_ids_from_app(request.app)
    devices = await companion_store.list_for_user(
        user.user_id,
        online_device_ids=online_ids,
    )
    return {"devices": [d.model_dump() for d in devices]}


@router.get("/owner/companion/devices")
async def owner_list_companion_devices(
    request: Request,
    _owner: Principal = Depends(require_owner),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
) -> dict[str, Any]:
    online_ids = _online_device_ids_from_app(request.app)
    devices = await companion_store.list_all_for_owner(online_device_ids=online_ids)
    return {"devices": [d.model_dump() for d in devices]}


@router.post("/owner/companion/devices/{device_id}/revoke")
async def owner_revoke_companion_device(
    device_id: str,
    request: Request,
    owner: Principal = Depends(require_owner),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        dto = await companion_store.revoke_device(device_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    hub = getattr(request.app.state, "companion_hub", None)
    if hub is not None and hasattr(hub, "revoke_device"):
        await hub.revoke_device(dto.device_id)

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="revoke_companion_device",
        risk_tier="high",
        outcome="executed",
        args_obj={"device_id": dto.device_id, "target_user_id": dto.user_id},
        result_obj={"revoked": True, "device_id": dto.device_id},
        device_id=dto.device_id,
    )
    dumped = dto.model_dump()
    return {"revoked": True, "device_id": dto.device_id, "device": dumped}


def _is_loopback_ws(websocket: WebSocket) -> bool:
    client = websocket.client
    host = _normalize_host_token(client.host if client else "")
    return host in _LOOPBACK_HOSTS


@router.websocket("/companion/ws")
async def companion_device_websocket(websocket: WebSocket) -> None:
    app = websocket.app
    settings = get_settings(websocket)  # type: ignore[arg-type]
    user_store: UserStore = get_user_store(websocket, settings)  # type: ignore[arg-type]
    companion_store: CompanionDeviceStore = get_companion_store(websocket, settings)  # type: ignore[arg-type]
    hub: CompanionRealtimeHub = get_companion_hub(websocket)  # type: ignore[arg-type]
    ledger: ReceiptLedger = get_receipt_ledger(websocket, settings)  # type: ignore[arg-type]

    raw_did = (websocket.query_params.get("device_id") or "").strip()
    auth_hdr = websocket.headers.get("authorization")
    provided_token = _extract_bearer_token(auth_hdr) or (
        (websocket.query_params.get("token") or "").strip() or None
    )
    act_as = (
        websocket.headers.get("x-act-as-user")
        or websocket.query_params.get("act_as_user")
        or ""
    ).strip()

    token_map = settings.api_tokens
    has_tokens = await user_store.has_any_configured_tokens(token_map)
    if not has_tokens and _is_loopback_ws(websocket):
        actor: Principal | None = Principal.from_user_id(OWNER_USER_ID)
    elif provided_token is not None:
        actor = await user_store.authenticate_token(provided_token, token_map)
    else:
        actor = None

    if actor is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing Bearer token",
        )

    if act_as:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=act_as if actor.is_owner else actor.user_id,
            session_id="companion-ws",
            tool_name="companion_ws_connect",
            risk_tier="high",
            outcome="denied",
            args_obj={"device_id": raw_did, "act_as_user": act_as},
            result_obj="X-Act-As-User impersonation is prohibited on Companion Device WebSocket",
            impersonated_by=actor.user_id if actor.is_owner else None,
            device_id=raw_did or None,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="X-Act-As-User impersonation cannot connect to Companion Device WebSocket",
        )

    try:
        clean_did = validate_companion_device_id(raw_did)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    device = await companion_store.get_device(clean_did, online_device_ids=hub.online_device_ids())
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Companion Device '{clean_did}' is not registered",
        )

    if device.user_id != actor.user_id:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=actor.user_id,
            session_id="companion-ws",
            tool_name="companion_ws_connect",
            risk_tier="high",
            outcome="denied",
            args_obj={"device_id": clean_did},
            result_obj=f"Companion Device '{clean_did}' belongs to another User",
            device_id=clean_did,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Companion Device belongs to another User",
        )

    if device.revoked:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=actor.user_id,
            session_id="companion-ws",
            tool_name="companion_ws_connect",
            risk_tier="high",
            outcome="denied",
            args_obj={"device_id": clean_did},
            result_obj=f"Companion Device '{clean_did}' has been revoked",
            device_id=clean_did,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Companion Device has been revoked by Owner",
        )

    await websocket.accept()
    conn = await hub.register_connection(
        user_id=actor.user_id,
        device_id=clean_did,
        platform=device.platform,
        capabilities=device.capabilities,
        websocket=websocket,
    )
    await companion_store.touch_last_seen(clean_did)
    _ = app

    try:
        while True:
            raw_text = await websocket.receive_text()
            try:
                frame = json.loads(raw_text)
            except json.JSONDecodeError:
                continue
            if not isinstance(frame, dict):
                continue

            msg_type = str(frame.get("type") or "").strip()
            if msg_type == "ping":
                await companion_store.touch_last_seen(clean_did)
                await hub.send_frame(conn, {"type": "pong"})
            elif msg_type == "capabilities.sync":
                raw_caps = frame.get("capabilities")
                if isinstance(raw_caps, list):
                    try:
                        updated = await companion_store.sync_capabilities_for_user_device(
                            user_id=actor.user_id,
                            device_id=clean_did,
                            capabilities=raw_caps,
                            online_device_ids=hub.online_device_ids(),
                        )
                        hub.update_online_capabilities(
                            actor.user_id,
                            clean_did,
                            updated.capabilities,
                        )
                    except (PermissionError, LookupError, ValueError):
                        pass
            elif msg_type == "action.result":
                await companion_store.touch_last_seen(clean_did)
                hub.resolve_action_result(
                    user_id=actor.user_id,
                    device_id=clean_did,
                    frame=frame,
                )
    except WebSocketDisconnect:
        pass
    finally:
        hub.unregister_connection(clean_did, websocket)


from __future__ import annotations

import inspect
from collections.abc import Awaitable
from typing import Annotated, Any, Literal, NoReturn
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse

from app.api.deps import (
    get_approval_store,
    get_bridge_store,
    get_companion_hub,
    get_companion_store,
    get_current_user,
    get_receipt_ledger,
    get_session_store,
    get_settings,
    require_owner,
    resolve_verified_companion_device_id,
)
from app.api.schemas import (
    BridgeWebhookAlertRequest,
    ConnectedDeviceActionRequest,
    CreateDeviceScheduleRequest,
    OnboardingMatchRequest,
    OnboardingStartFlowRequest,
    OnboardingSubmitStepRequest,
    OwnerBridgeAccessPolicyRequest,
    OwnerDeviceRiskTierRequest,
    OwnerRegisterBridgeRequest,
    OwnerSyncBridgeRequest,
    UpdateDeviceScheduleRequest,
)
from app.bridges.store import (
    BridgeStore,
    validate_create_schedule_payload,
    validate_schedule_id,
    validate_update_schedule_payload,
)
from app.core.config import Settings
from app.devices.hub import CompanionRealtimeHub
from app.devices.store import CompanionDeviceStore
from app.memory.session_store import SessionStore
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger
from app.security.risk_gate import ApprovalStore, session_has_untrusted_external_history

router = APIRouter(prefix="/api/v1", tags=["bridges"])

_HIGH_RISK_SCHEDULE_DENIED_MSG = (
    "Không thể thiết lập hoặc kích hoạt lịch tự động cho thiết bị có mức rủi ro cao (HIGH) "
    "để đảm bảo an ninh vật lý. Vui lòng điều khiển trực tiếp kèm xác thực phê duyệt."
)
_UNSUPPORTED_SCHEDULE_BRIDGE_MSG = (
    "Cầu nối '{bridge_id}' hiện chưa hỗ trợ quản lý lịch hẹn thiết bị."
)


async def _append_schedule_receipt(
    ledger: ReceiptLedger,
    *,
    user: Principal,
    session_id: str,
    tool_name: str,
    risk_tier: str,
    outcome: Literal["executed", "denied", "error"],
    args_obj: dict[str, Any],
    result_obj: Any,
    companion_device_id: str | None,
) -> None:
    await ledger.append_receipt(
        receipt_type="agent.tool_call.v1",
        user_id=user.user_id,
        session_id=session_id,
        tool_name=tool_name,
        risk_tier=risk_tier,
        outcome=outcome,
        args_obj=args_obj,
        result_obj=result_obj,
        impersonated_by=user.impersonated_by,
        device_id=companion_device_id,
    )


async def _reject_schedule(
    ledger: ReceiptLedger,
    *,
    user: Principal,
    session_id: str,
    tool_name: str,
    risk_tier: str,
    args_obj: dict[str, Any],
    status_code: int,
    detail: str,
    companion_device_id: str | None,
    outcome: Literal["denied", "error"] = "denied",
) -> NoReturn:
    await _append_schedule_receipt(
        ledger,
        user=user,
        session_id=session_id,
        tool_name=tool_name,
        risk_tier=risk_tier,
        outcome=outcome,
        args_obj=args_obj,
        result_obj=detail,
        companion_device_id=companion_device_id,
    )
    raise HTTPException(status_code=status_code, detail=detail)


async def _call_schedule_bridge_mutation(
    coro: Awaitable[Any],
    *,
    ledger: ReceiptLedger,
    user: Principal,
    session_id: str,
    tool_name: str,
    risk_tier: str,
    args_obj: dict[str, Any],
    companion_device_id: str | None,
) -> Any:
    try:
        return await coro
    except NotImplementedError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier=risk_tier,
            args_obj=args_obj,
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=str(exc),
            companion_device_id=companion_device_id,
            outcome="denied",
        )
    except PermissionError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier=risk_tier,
            args_obj=args_obj,
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
            companion_device_id=companion_device_id,
            outcome="denied",
        )
    except LookupError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier=risk_tier,
            args_obj=args_obj,
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
            companion_device_id=companion_device_id,
            outcome="error",
        )
    except ValueError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier=risk_tier,
            args_obj=args_obj,
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            companion_device_id=companion_device_id,
            outcome="denied",
        )
    except RuntimeError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier=risk_tier,
            args_obj=args_obj,
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
            companion_device_id=companion_device_id,
            outcome="error",
        )


@router.get("/owner/bridges")
async def owner_list_bridges(
    _owner: Principal = Depends(require_owner),
    bridge_store: BridgeStore = Depends(get_bridge_store),
) -> dict[str, Any]:
    bridges = await bridge_store.list_bridges_for_owner()
    return {"bridges": bridges}


@router.post("/owner/bridges")
async def owner_register_or_update_bridge(
    req: OwnerRegisterBridgeRequest,
    owner: Principal = Depends(require_owner),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        bridge = await bridge_store.upsert_bridge(
            bridge_id=req.bridge_id,
            display_name=req.display_name,
            base_url=req.base_url,
            bridge_token=req.bridge_token,
            webhook_secret=req.webhook_secret,
            is_enabled=req.is_enabled,
            supports_schedules=req.supports_schedules,
            supports_onboarding=req.supports_onboarding,
            discovery_hints=req.discovery_hints,
            devices=req.devices,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="register_device_bridge",
        risk_tier="high",
        outcome="executed",
        args_obj={
            "bridge_id": bridge["bridge_id"],
            "base_url": bridge["base_url"],
            "is_enabled": bridge["is_enabled"],
            "device_count": bridge["device_count"],
        },
        result_obj={"bridge_id": bridge["bridge_id"], "updated": True},
    )
    return {"bridge": bridge}


@router.post("/owner/bridges/{bridge_id}/health")
async def owner_check_bridge_health(
    bridge_id: str,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        health = await bridge_store.check_bridge_health(
            bridge_id,
            transport=settings._bridge_transport,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="check_device_bridge_health",
        risk_tier="low",
        outcome="executed" if health["reachable"] else "error",
        args_obj={"bridge_id": bridge_id},
        result_obj={"reachable": health["reachable"], "status": health["status"]},
    )
    return health


@router.post("/owner/bridges/{bridge_id}/sync")
async def owner_sync_bridge_devices(
    bridge_id: str,
    req: OwnerSyncBridgeRequest | None = Body(default=None),
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        synced = await bridge_store.sync_bridge_devices(
            bridge_id,
            inline_devices=(req.devices if req is not None else None),
            transport=settings._bridge_transport,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="sync_device_bridge",
        risk_tier="medium",
        outcome="executed",
        args_obj={"bridge_id": bridge_id},
        result_obj={"synced_count": synced["synced_count"]},
    )
    return synced


@router.delete("/owner/bridges/{bridge_id}")
async def owner_delete_bridge(
    bridge_id: str,
    owner: Principal = Depends(require_owner),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        deleted = await bridge_store.delete_bridge(bridge_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device Bridge not found")

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="delete_device_bridge",
        risk_tier="high",
        outcome="executed",
        args_obj={"bridge_id": bridge_id},
        result_obj={"deleted": True},
    )
    return {"deleted": True, "bridge_id": bridge_id}


@router.get("/devices/connected")
async def list_connected_devices(
    user: Principal = Depends(get_current_user),
    bridge_store: BridgeStore = Depends(get_bridge_store),
) -> dict[str, Any]:
    devices = await bridge_store.list_connected_devices_for_user(user)
    can_onboard = await bridge_store.can_user_onboard_devices(user)
    return {
        "devices": [d.model_dump() for d in devices],
        "can_onboard_devices": can_onboard,
    }


@router.patch("/owner/bridges/devices/{device_id}")
async def owner_update_connected_device_risk_tier(
    device_id: str,
    req: OwnerDeviceRiskTierRequest,
    owner: Principal = Depends(require_owner),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        updated = await bridge_store.update_device_risk_tier(device_id, req.risk_tier)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="update_connected_device_risk_tier",
        risk_tier="high",
        outcome="executed",
        args_obj={"device_id": device_id, "risk_tier": req.risk_tier},
        result_obj=updated.model_dump(),
    )
    return updated.model_dump()


@router.get("/owner/bridges/access-policy/{user_id}")
async def owner_get_bridge_access_policy(
    user_id: str,
    _owner: Principal = Depends(require_owner),
    bridge_store: BridgeStore = Depends(get_bridge_store),
) -> dict[str, Any]:
    try:
        return await bridge_store.get_user_access_policy(user_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.put("/owner/bridges/access-policy/{user_id}")
async def owner_put_bridge_access_policy(
    user_id: str,
    req: OwnerBridgeAccessPolicyRequest,
    owner: Principal = Depends(require_owner),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        saved = await bridge_store.save_user_access_policy(
            user_id,
            bridge_ids=req.bridge_ids,
            areas=req.areas,
            device_ids=req.device_ids,
            risk_tier_overrides=req.risk_tier_overrides,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="update_bridge_access_policy",
        risk_tier="high",
        outcome="executed",
        args_obj={"target_user_id": saved["user_id"], **req.model_dump()},
        result_obj=saved,
    )
    return saved


@router.get("/devices/connected/{device_id}")
async def get_connected_device_state(
    device_id: str,
    user: Principal = Depends(get_current_user),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        device = await bridge_store.get_authorized_device_for_user(user, device_id)
    except PermissionError as exc:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=user.user_id,
            session_id="http",
            tool_name="list_connected_devices",
            risk_tier="low",
            outcome="denied",
            args_obj={"device_id": device_id},
            result_obj=str(exc),
            impersonated_by=user.impersonated_by,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return {"device": device.model_dump()}


@router.post("/devices/connected/{device_id}/action")
async def execute_connected_device_action(
    device_id: str,
    req: ConnectedDeviceActionRequest,
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    approval_store: ApprovalStore = Depends(get_approval_store),
    session_store: SessionStore = Depends(get_session_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> Any:
    raw_sid = (req.session_id or "").strip()
    session_ref = raw_sid or f"device_{uuid4().hex[:8]}"
    args_dict: dict[str, Any] = {"device_id": device_id, "action": req.action}
    if req.value is not None:
        args_dict["value"] = req.value

    companion_did = await resolve_verified_companion_device_id(
        x_companion_device_id,
        user=user,
        session_id=session_ref,
        tool_name="control_connected_device",
        companion_store=companion_store,
        ledger=ledger,
        online_device_ids=companion_hub.online_device_ids(),
        args_obj=args_dict,
    )

    try:
        device = await bridge_store.get_authorized_device_for_user(user, device_id)
    except PermissionError as exc:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=user.user_id,
            session_id=session_ref,
            tool_name="control_connected_device",
            risk_tier="high",
            outcome="denied",
            args_obj=args_dict,
            result_obj=str(exc),
            impersonated_by=user.impersonated_by,
            device_id=companion_did,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    if device.control_type == "sensor":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Read-only sensor Connected Device does not accept control actions",
        )
    if req.action == "set_value" and req.value is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Action 'set_value' requires a non-null 'value'",
        )

    args_dict["device_id"] = device.device_id
    taint_warning = False
    if raw_sid:
        try:
            existing_sess = await session_store.get_agent_session_if_exists(raw_sid, user.user_id)
            if existing_sess is not None:
                taint_warning = session_has_untrusted_external_history(existing_sess)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    effective_tier = "high" if taint_warning else device.risk_tier
    if effective_tier == "high":
        appr_args = dict(args_dict)
        if taint_warning:
            appr_args["taint_source"] = "untrusted_external_content"
        appr = await approval_store.create_pending(
            session_id=session_ref,
            user_id=user.user_id,
            tool_name="control_connected_device",
            arguments=args_dict,
            risk_tier="high",
            requires_owner=False,
            taint_source="untrusted_external_content" if taint_warning else None,
            companion_device_id=companion_did,
        )
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=user.user_id,
            session_id=session_ref,
            tool_name="control_connected_device",
            risk_tier="high",
            outcome="pending_approval",
            args_obj=appr_args,
            result_obj={"approval_id": appr.approval_id, "taint_warning": taint_warning},
            impersonated_by=user.impersonated_by,
            device_id=companion_did,
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "status": "pending_approval",
                "approval_request": appr.model_dump(),
                "taint_warning": taint_warning,
            },
        )

    try:
        updated = await bridge_store.execute_device_action(
            user,
            device_id=device.device_id,
            action=req.action,
            value=req.value,
            transport=settings._bridge_transport,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=user.user_id,
            session_id=session_ref,
            tool_name="control_connected_device",
            risk_tier=effective_tier,
            outcome="error",
            args_obj=args_dict,
            result_obj=str(exc),
            impersonated_by=user.impersonated_by,
            device_id=companion_did,
        )
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="agent.tool_call.v1",
        user_id=user.user_id,
        session_id=session_ref,
        tool_name="control_connected_device",
        risk_tier=effective_tier,
        outcome="executed",
        args_obj=args_dict,
        result_obj=updated.model_dump(),
        impersonated_by=user.impersonated_by,
        device_id=companion_did,
    )
    return {"status": "ok", "device": updated.model_dump()}


@router.get("/devices/connected/{device_id}/schedules")
async def list_connected_device_schedules(
    device_id: str,
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    companion_did = await resolve_verified_companion_device_id(
        x_companion_device_id,
        user=user,
        session_id="http",
        tool_name="list_device_schedules",
        companion_store=companion_store,
        ledger=ledger,
        online_device_ids=companion_hub.online_device_ids(),
        args_obj={"device_id": device_id},
    )
    try:
        device = await bridge_store.get_authorized_device_for_user(user, device_id)
    except PermissionError as exc:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=user.user_id,
            session_id="http",
            tool_name="list_device_schedules",
            risk_tier="low",
            outcome="denied",
            args_obj={"device_id": device_id},
            result_obj=str(exc),
            impersonated_by=user.impersonated_by,
            device_id=companion_did,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    try:
        supported, schedules = await bridge_store.list_device_schedules(
            device,
            transport=settings._bridge_transport,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return {
        "device_id": device.device_id,
        "supports_schedules": supported,
        "schedules": [s.model_dump() for s in schedules],
    }


@router.post(
    "/devices/connected/{device_id}/schedules",
    status_code=status.HTTP_201_CREATED,
)
async def create_connected_device_schedule(
    device_id: str,
    req: CreateDeviceScheduleRequest,
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    session_ref = f"sched_{uuid4().hex[:8]}"
    raw_args = {"device_id": device_id, **req.model_dump(exclude_none=True)}
    companion_did = await resolve_verified_companion_device_id(
        x_companion_device_id,
        user=user,
        session_id=session_ref,
        tool_name="create_device_schedule",
        companion_store=companion_store,
        ledger=ledger,
        online_device_ids=companion_hub.online_device_ids(),
        args_obj=raw_args,
    )

    try:
        device = await bridge_store.get_authorized_device_for_user(user, device_id)
    except PermissionError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="create_device_schedule",
            risk_tier="high",
            args_obj=raw_args,
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
            companion_device_id=companion_did,
        )
    except LookupError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="create_device_schedule",
            risk_tier="low",
            args_obj=raw_args,
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
            companion_device_id=companion_did,
            outcome="error",
        )

    req_args = {"device_id": device.device_id, **req.model_dump(exclude_none=True)}
    if device.control_type == "sensor":
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="create_device_schedule",
            risk_tier=device.risk_tier,
            args_obj=req_args,
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Thiết bị cảm biến chỉ đọc không hỗ trợ thiết lập lịch điều khiển.",
            companion_device_id=companion_did,
        )

    if device.risk_tier == "high":
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="create_device_schedule",
            risk_tier="high",
            args_obj=req_args,
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_HIGH_RISK_SCHEDULE_DENIED_MSG,
            companion_device_id=companion_did,
        )

    try:
        normalized = validate_create_schedule_payload(device, req)
    except ValueError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="create_device_schedule",
            risk_tier=device.risk_tier,
            args_obj=req_args,
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            companion_device_id=companion_did,
        )

    audit_args = {"device_id": device.device_id, **normalized}
    if not device.supports_schedules:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="create_device_schedule",
            risk_tier=device.risk_tier,
            args_obj=audit_args,
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=_UNSUPPORTED_SCHEDULE_BRIDGE_MSG.format(bridge_id=device.bridge_id),
            companion_device_id=companion_did,
        )

    created = await _call_schedule_bridge_mutation(
        bridge_store.create_device_schedule(
            device,
            payload=normalized,
            transport=settings._bridge_transport,
        ),
        ledger=ledger,
        user=user,
        session_id=session_ref,
        tool_name="create_device_schedule",
        risk_tier=device.risk_tier,
        args_obj=audit_args,
        companion_device_id=companion_did,
    )

    await _append_schedule_receipt(
        ledger,
        user=user,
        session_id=session_ref,
        tool_name="create_device_schedule",
        risk_tier=device.risk_tier,
        outcome="executed",
        args_obj=audit_args,
        result_obj=created.model_dump(),
        companion_device_id=companion_did,
    )
    return {"status": "ok", "schedule": created.model_dump()}


@router.patch("/devices/connected/{device_id}/schedules/{schedule_id}")
async def update_connected_device_schedule(
    device_id: str,
    schedule_id: str,
    req: UpdateDeviceScheduleRequest,
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    session_ref = f"sched_{uuid4().hex[:8]}"
    raw_args = {
        "device_id": device_id,
        "schedule_id": schedule_id,
        **req.model_dump(exclude_unset=True),
    }
    companion_did = await resolve_verified_companion_device_id(
        x_companion_device_id,
        user=user,
        session_id=session_ref,
        tool_name="update_device_schedule",
        companion_store=companion_store,
        ledger=ledger,
        online_device_ids=companion_hub.online_device_ids(),
        args_obj=raw_args,
    )

    try:
        device = await bridge_store.get_authorized_device_for_user(user, device_id)
    except PermissionError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="update_device_schedule",
            risk_tier="high",
            args_obj=raw_args,
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
            companion_device_id=companion_did,
        )
    except LookupError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="update_device_schedule",
            risk_tier="low",
            args_obj=raw_args,
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
            companion_device_id=companion_did,
            outcome="error",
        )

    if device.control_type == "sensor":
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="update_device_schedule",
            risk_tier=device.risk_tier,
            args_obj=raw_args,
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Thiết bị cảm biến chỉ đọc không hỗ trợ thiết lập lịch điều khiển.",
            companion_device_id=companion_did,
        )

    if device.risk_tier == "high":
        is_disable_only = req.model_fields_set == {"enabled"} and req.enabled is False
        if not is_disable_only:
            await _reject_schedule(
                ledger,
                user=user,
                session_id=session_ref,
                tool_name="update_device_schedule",
                risk_tier="high",
                args_obj=raw_args,
                status_code=status.HTTP_403_FORBIDDEN,
                detail=_HIGH_RISK_SCHEDULE_DENIED_MSG,
                companion_device_id=companion_did,
            )

    try:
        clean_sid = validate_schedule_id(schedule_id)
        patch_payload = validate_update_schedule_payload(device, req)
    except ValueError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="update_device_schedule",
            risk_tier=device.risk_tier,
            args_obj=raw_args,
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            companion_device_id=companion_did,
        )

    audit_args = {"device_id": device.device_id, "schedule_id": clean_sid, **patch_payload}
    if not device.supports_schedules:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="update_device_schedule",
            risk_tier=device.risk_tier,
            args_obj=audit_args,
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=_UNSUPPORTED_SCHEDULE_BRIDGE_MSG.format(bridge_id=device.bridge_id),
            companion_device_id=companion_did,
        )

    updated = await _call_schedule_bridge_mutation(
        bridge_store.update_device_schedule(
            device,
            schedule_id=clean_sid,
            payload=patch_payload,
            transport=settings._bridge_transport,
        ),
        ledger=ledger,
        user=user,
        session_id=session_ref,
        tool_name="update_device_schedule",
        risk_tier=device.risk_tier,
        args_obj=audit_args,
        companion_device_id=companion_did,
    )

    await _append_schedule_receipt(
        ledger,
        user=user,
        session_id=session_ref,
        tool_name="update_device_schedule",
        risk_tier=device.risk_tier,
        outcome="executed",
        args_obj=audit_args,
        result_obj=updated.model_dump(),
        companion_device_id=companion_did,
    )
    return {"status": "ok", "schedule": updated.model_dump()}


@router.delete("/devices/connected/{device_id}/schedules/{schedule_id}")
async def delete_connected_device_schedule(
    device_id: str,
    schedule_id: str,
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    session_ref = f"sched_{uuid4().hex[:8]}"
    raw_args = {"device_id": device_id, "schedule_id": schedule_id}
    companion_did = await resolve_verified_companion_device_id(
        x_companion_device_id,
        user=user,
        session_id=session_ref,
        tool_name="delete_device_schedule",
        companion_store=companion_store,
        ledger=ledger,
        online_device_ids=companion_hub.online_device_ids(),
        args_obj=raw_args,
    )

    try:
        device = await bridge_store.get_authorized_device_for_user(user, device_id)
    except PermissionError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="delete_device_schedule",
            risk_tier="high",
            args_obj=raw_args,
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
            companion_device_id=companion_did,
        )
    except LookupError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="delete_device_schedule",
            risk_tier="low",
            args_obj=raw_args,
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
            companion_device_id=companion_did,
            outcome="error",
        )

    try:
        clean_sid = validate_schedule_id(schedule_id)
    except ValueError as exc:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="delete_device_schedule",
            risk_tier=device.risk_tier,
            args_obj={"device_id": device.device_id, "schedule_id": schedule_id},
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
            companion_device_id=companion_did,
        )

    audit_args = {"device_id": device.device_id, "schedule_id": clean_sid}
    if not device.supports_schedules:
        await _reject_schedule(
            ledger,
            user=user,
            session_id=session_ref,
            tool_name="delete_device_schedule",
            risk_tier=device.risk_tier,
            args_obj=audit_args,
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=_UNSUPPORTED_SCHEDULE_BRIDGE_MSG.format(bridge_id=device.bridge_id),
            companion_device_id=companion_did,
        )

    res = await _call_schedule_bridge_mutation(
        bridge_store.delete_device_schedule(
            device,
            schedule_id=clean_sid,
            transport=settings._bridge_transport,
        ),
        ledger=ledger,
        user=user,
        session_id=session_ref,
        tool_name="delete_device_schedule",
        risk_tier=device.risk_tier,
        args_obj=audit_args,
        companion_device_id=companion_did,
    )

    await _append_schedule_receipt(
        ledger,
        user=user,
        session_id=session_ref,
        tool_name="delete_device_schedule",
        risk_tier=device.risk_tier,
        outcome="executed",
        args_obj=audit_args,
        result_obj=res,
        companion_device_id=companion_did,
    )
    return res


async def _dispatch_bridge_alert_listeners(
    request: Request,
    alert_frame: dict[str, Any],
) -> None:
    recipients = {str(u) for u in (alert_frame.get("recipient_user_ids") or [])}
    listeners = getattr(request.app.state, "bridge_alert_listeners", None)
    if not isinstance(listeners, list):
        return
    for listener in list(listeners):
        if callable(listener):
            res = listener(dict(alert_frame), set(recipients))
            if inspect.isawaitable(res):
                await res


@router.post("/bridges/{bridge_id}/webhook")
async def receive_bridge_alert_webhook(
    bridge_id: str,
    req: BridgeWebhookAlertRequest,
    request: Request,
    webhook_secret: Annotated[str | None, Header(alias="X-Bridge-Webhook-Secret")] = None,
    bridge_store: BridgeStore = Depends(get_bridge_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    secret_valid = await bridge_store.verify_webhook_secret(bridge_id, webhook_secret)
    tier = "high" if req.severity == "critical" else ("medium" if req.severity == "warning" else "low")
    if not secret_valid:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=f"bridge:{bridge_id}",
            session_id="bridge-webhook",
            tool_name="bridge_webhook_alert",
            risk_tier=tier,
            outcome="denied",
            args_obj={"bridge_id": bridge_id, "device_id": req.device_id, "severity": req.severity},
            result_obj="Invalid or missing X-Bridge-Webhook-Secret",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Bridge-Webhook-Secret",
        )

    alert_frame = await bridge_store.record_webhook_alert(
        bridge_id=bridge_id,
        device_id=req.device_id,
        severity=req.severity,
        title=req.title,
        message=req.message,
        state=req.state,
        attributes=req.attributes,
    )
    rec = await ledger.append_receipt(
        receipt_type="agent.tool_call.v1",
        user_id=f"bridge:{alert_frame['bridge_id']}",
        session_id="bridge-webhook",
        tool_name="bridge_webhook_alert",
        risk_tier=tier,
        outcome="executed",
        args_obj={
            "bridge_id": alert_frame["bridge_id"],
            "device_id": alert_frame["device_id"],
            "severity": alert_frame["severity"],
            "title": alert_frame["title"],
        },
        result_obj={
            "alert_id": alert_frame["alert_id"],
            "recipient_user_ids": alert_frame["recipient_user_ids"],
        },
    )
    await _dispatch_bridge_alert_listeners(request, alert_frame)
    return {
        "status": "ok",
        "alert_id": alert_frame["alert_id"],
        "bridge_id": alert_frame["bridge_id"],
        "device_id": alert_frame["device_id"],
        "severity": alert_frame["severity"],
        "recipient_user_ids": alert_frame["recipient_user_ids"],
        "receipt_seq": int(rec["sequence"]),
    }


@router.get("/devices/alerts")
async def list_user_bridge_alerts(
    limit: int = Query(default=50, ge=1, le=200),
    user: Principal = Depends(get_current_user),
    bridge_store: BridgeStore = Depends(get_bridge_store),
) -> dict[str, Any]:
    alerts = await bridge_store.list_alerts_for_user(user, limit=limit)
    return {"alerts": alerts}


@router.get("/owner/bridges/alerts")
async def owner_list_bridge_alerts(
    limit: int = Query(default=50, ge=1, le=200),
    owner: Principal = Depends(require_owner),
    bridge_store: BridgeStore = Depends(get_bridge_store),
) -> dict[str, Any]:
    alerts = await bridge_store.list_alerts_for_user(owner, limit=limit)
    return {"alerts": alerts}


async def _append_onboarding_receipt(
    ledger: ReceiptLedger,
    *,
    user: Principal,
    session_id: str,
    tool_name: str,
    risk_tier: str,
    outcome: Literal["executed", "denied", "error"],
    args_obj: dict[str, Any],
    result_obj: Any,
    companion_device_id: str | None,
) -> None:
    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=user.user_id,
        session_id=session_id,
        tool_name=tool_name,
        risk_tier=risk_tier,
        outcome=outcome,
        args_obj=args_obj,
        result_obj=result_obj,
        impersonated_by=user.impersonated_by,
        device_id=companion_device_id,
    )


async def _require_owner_for_onboarding(
    user: Principal,
    *,
    ledger: ReceiptLedger,
    session_id: str,
    tool_name: str,
    args_obj: dict[str, Any],
    companion_device_id: str | None,
) -> Principal:
    if not user.is_owner:
        detail = "Owner privilege required for Device Onboarding"
        await _append_onboarding_receipt(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier="high",
            outcome="denied",
            args_obj=args_obj,
            result_obj=detail,
            companion_device_id=companion_device_id,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
    return user


async def _call_onboarding_bridge_op(
    coro: Awaitable[Any],
    *,
    ledger: ReceiptLedger,
    user: Principal,
    session_id: str,
    tool_name: str,
    args_obj: dict[str, Any],
    companion_device_id: str | None,
) -> Any:
    try:
        return await coro
    except NotImplementedError as exc:
        await _append_onboarding_receipt(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier="high",
            outcome="denied",
            args_obj=args_obj,
            result_obj=str(exc),
            companion_device_id=companion_device_id,
        )
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
    except PermissionError as exc:
        await _append_onboarding_receipt(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier="high",
            outcome="denied",
            args_obj=args_obj,
            result_obj=str(exc),
            companion_device_id=companion_device_id,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        await _append_onboarding_receipt(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier="medium",
            outcome="error",
            args_obj=args_obj,
            result_obj=str(exc),
            companion_device_id=companion_device_id,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        await _append_onboarding_receipt(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier="medium",
            outcome="denied",
            args_obj=args_obj,
            result_obj=str(exc),
            companion_device_id=companion_device_id,
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        await _append_onboarding_receipt(
            ledger,
            user=user,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier="high",
            outcome="error",
            args_obj=args_obj,
            result_obj=str(exc),
            companion_device_id=companion_device_id,
        )
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


async def _auto_sync_after_onboarding_entry(
    bridge_id: str,
    *,
    bridge_store: BridgeStore,
    settings: Settings,
) -> dict[str, Any]:
    # Owner inherently holds full access to all bridges and devices after sync.
    return await bridge_store.sync_bridge_devices(
        bridge_id,
        transport=settings._bridge_transport,
    )


@router.get("/devices/onboarding/options")
async def list_device_onboarding_options(
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    session_ref = f"onb_{uuid4().hex[:8]}"
    companion_did = await resolve_verified_companion_device_id(
        x_companion_device_id,
        user=user,
        session_id=session_ref,
        tool_name="list_onboarding_options",
        companion_store=companion_store,
        ledger=ledger,
        receipt_type="owner.admin.v1",
        online_device_ids=companion_hub.online_device_ids(),
        args_obj={},
    )
    owner = await _require_owner_for_onboarding(
        user,
        ledger=ledger,
        session_id=session_ref,
        tool_name="list_onboarding_options",
        args_obj={},
        companion_device_id=companion_did,
    )
    result = await bridge_store.list_onboarding_options(transport=settings._bridge_transport)
    await _append_onboarding_receipt(
        ledger,
        user=owner,
        session_id=session_ref,
        tool_name="list_onboarding_options",
        risk_tier="low",
        outcome="executed",
        args_obj={},
        result_obj={
            "bridge_count": len(result["bridges"]),
            "option_count": len(result["options"]),
        },
        companion_device_id=companion_did,
    )
    return result


@router.post("/devices/onboarding/match")
async def match_device_onboarding_candidates(
    req: OnboardingMatchRequest,
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    session_ref = f"onb_{uuid4().hex[:8]}"
    audit_args = {"candidate_count": len(req.candidates)}
    companion_did = await resolve_verified_companion_device_id(
        x_companion_device_id,
        user=user,
        session_id=session_ref,
        tool_name="match_onboarding_candidates",
        companion_store=companion_store,
        ledger=ledger,
        receipt_type="owner.admin.v1",
        online_device_ids=companion_hub.online_device_ids(),
        args_obj=audit_args,
    )
    owner = await _require_owner_for_onboarding(
        user,
        ledger=ledger,
        session_id=session_ref,
        tool_name="match_onboarding_candidates",
        args_obj=audit_args,
        companion_device_id=companion_did,
    )
    result = await bridge_store.match_onboarding_candidates(req.candidates)
    await _append_onboarding_receipt(
        ledger,
        user=owner,
        session_id=session_ref,
        tool_name="match_onboarding_candidates",
        risk_tier="low",
        outcome="executed",
        args_obj=audit_args,
        result_obj={
            "total_count": result["total_count"],
            "matched_count": result["matched_count"],
        },
        companion_device_id=companion_did,
    )
    return result


@router.post("/devices/onboarding/bridges/{bridge_id}/flows")
async def start_device_onboarding_flow(
    bridge_id: str,
    req: OnboardingStartFlowRequest,
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    session_ref = f"onb_{uuid4().hex[:8]}"
    audit_args: dict[str, Any] = {
        "bridge_id": bridge_id,
        "handler": req.handler,
        "has_flow_id": bool(req.flow_id),
        "discovery_keys": sorted(req.discovery_data.keys()),
    }
    companion_did = await resolve_verified_companion_device_id(
        x_companion_device_id,
        user=user,
        session_id=session_ref,
        tool_name="start_device_onboarding",
        companion_store=companion_store,
        ledger=ledger,
        receipt_type="owner.admin.v1",
        online_device_ids=companion_hub.online_device_ids(),
        args_obj=audit_args,
    )
    owner = await _require_owner_for_onboarding(
        user,
        ledger=ledger,
        session_id=session_ref,
        tool_name="start_device_onboarding",
        args_obj=audit_args,
        companion_device_id=companion_did,
    )
    step = await _call_onboarding_bridge_op(
        bridge_store.start_onboarding_flow(
            bridge_id,
            handler=req.handler,
            flow_id=req.flow_id,
            discovery_data=req.discovery_data,
            transport=settings._bridge_transport,
        ),
        ledger=ledger,
        user=owner,
        session_id=session_ref,
        tool_name="start_device_onboarding",
        args_obj=audit_args,
        companion_device_id=companion_did,
    )

    response: dict[str, Any] = {
        "status": "ok",
        "bridge_id": bridge_id,
        "step": step,
    }
    receipt_result: dict[str, Any] = {
        "bridge_id": bridge_id,
        "flow_id": step.get("flow_id"),
        "step_type": step.get("step_type"),
    }
    if step.get("step_type") == "create_entry":
        synced = await _call_onboarding_bridge_op(
            _auto_sync_after_onboarding_entry(
                bridge_id,
                bridge_store=bridge_store,
                settings=settings,
            ),
            ledger=ledger,
            user=owner,
            session_id=session_ref,
            tool_name="start_device_onboarding",
            args_obj=audit_args,
            companion_device_id=companion_did,
        )
        response["synced_devices_count"] = synced["synced_count"]
        response["synced_devices"] = synced["devices"]
        receipt_result["synced_devices_count"] = synced["synced_count"]

    await _append_onboarding_receipt(
        ledger,
        user=owner,
        session_id=session_ref,
        tool_name="start_device_onboarding",
        risk_tier="high",
        outcome="executed",
        args_obj=audit_args,
        result_obj=receipt_result,
        companion_device_id=companion_did,
    )
    return response


@router.post("/devices/onboarding/bridges/{bridge_id}/flows/{flow_id}")
async def submit_device_onboarding_step(
    bridge_id: str,
    flow_id: str,
    req: OnboardingSubmitStepRequest,
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    session_ref = f"onb_{uuid4().hex[:8]}"
    # Log field names only so device credentials (passwords/PINs/API keys) never enter audit receipts.
    audit_args: dict[str, Any] = {
        "bridge_id": bridge_id,
        "flow_id": flow_id,
        "submitted_fields": sorted(req.user_input.keys()),
        "next_step_id": req.next_step_id,
    }
    companion_did = await resolve_verified_companion_device_id(
        x_companion_device_id,
        user=user,
        session_id=session_ref,
        tool_name="submit_device_onboarding",
        companion_store=companion_store,
        ledger=ledger,
        receipt_type="owner.admin.v1",
        online_device_ids=companion_hub.online_device_ids(),
        args_obj=audit_args,
    )
    owner = await _require_owner_for_onboarding(
        user,
        ledger=ledger,
        session_id=session_ref,
        tool_name="submit_device_onboarding",
        args_obj=audit_args,
        companion_device_id=companion_did,
    )
    step = await _call_onboarding_bridge_op(
        bridge_store.submit_onboarding_step(
            bridge_id,
            flow_id,
            user_input=req.user_input,
            next_step_id=req.next_step_id,
            transport=settings._bridge_transport,
        ),
        ledger=ledger,
        user=owner,
        session_id=session_ref,
        tool_name="submit_device_onboarding",
        args_obj=audit_args,
        companion_device_id=companion_did,
    )

    response: dict[str, Any] = {
        "status": "ok",
        "bridge_id": bridge_id,
        "step": step,
    }
    receipt_result: dict[str, Any] = {
        "bridge_id": bridge_id,
        "flow_id": step.get("flow_id", flow_id),
        "step_type": step.get("step_type"),
        "has_errors": bool(step.get("errors")),
    }
    if step.get("step_type") == "create_entry":
        synced = await _call_onboarding_bridge_op(
            _auto_sync_after_onboarding_entry(
                bridge_id,
                bridge_store=bridge_store,
                settings=settings,
            ),
            ledger=ledger,
            user=owner,
            session_id=session_ref,
            tool_name="submit_device_onboarding",
            args_obj=audit_args,
            companion_device_id=companion_did,
        )
        response["synced_devices_count"] = synced["synced_count"]
        response["synced_devices"] = synced["devices"]
        receipt_result["synced_devices_count"] = synced["synced_count"]

    await _append_onboarding_receipt(
        ledger,
        user=owner,
        session_id=session_ref,
        tool_name="submit_device_onboarding",
        risk_tier="high",
        outcome="executed",
        args_obj=audit_args,
        result_obj=receipt_result,
        companion_device_id=companion_did,
    )
    return response


@router.delete("/devices/onboarding/bridges/{bridge_id}/flows/{flow_id}")
async def cancel_device_onboarding_flow(
    bridge_id: str,
    flow_id: str,
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    session_ref = f"onb_{uuid4().hex[:8]}"
    audit_args = {"bridge_id": bridge_id, "flow_id": flow_id}
    companion_did = await resolve_verified_companion_device_id(
        x_companion_device_id,
        user=user,
        session_id=session_ref,
        tool_name="cancel_device_onboarding",
        companion_store=companion_store,
        ledger=ledger,
        receipt_type="owner.admin.v1",
        online_device_ids=companion_hub.online_device_ids(),
        args_obj=audit_args,
    )
    owner = await _require_owner_for_onboarding(
        user,
        ledger=ledger,
        session_id=session_ref,
        tool_name="cancel_device_onboarding",
        args_obj=audit_args,
        companion_device_id=companion_did,
    )
    res = await _call_onboarding_bridge_op(
        bridge_store.cancel_onboarding_flow(
            bridge_id,
            flow_id,
            transport=settings._bridge_transport,
        ),
        ledger=ledger,
        user=owner,
        session_id=session_ref,
        tool_name="cancel_device_onboarding",
        args_obj=audit_args,
        companion_device_id=companion_did,
    )
    await _append_onboarding_receipt(
        ledger,
        user=owner,
        session_id=session_ref,
        tool_name="cancel_device_onboarding",
        risk_tier="medium",
        outcome="executed",
        args_obj=audit_args,
        result_obj=res,
        companion_device_id=companion_did,
    )
    return res

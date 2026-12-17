from __future__ import annotations

import asyncio
import contextlib
import hmac
import inspect
import ipaddress
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from bridges.sdk.models import (
    VALID_ALERT_SEVERITIES,
    VALID_CONNECTED_DEVICE_ACTIONS,
    AlertSeverity,
    BridgeActionError,
    ControlType,
    DeviceDefinition,
    DeviceNotFoundError,
    DeviceSchedule,
    DeviceScheduleCreate,
    DeviceScheduleUpdate,
    DeviceState,
    DiscoveryHint,
    ExecuteCommand,
    ExecuteRequest,
    OnboardingFlowNotFoundError,
    OnboardingOption,
    OnboardingStartRequest,
    OnboardingStep,
    OnboardingSubmitRequest,
    RiskTier,
    ScheduleNotFoundError,
    validate_bridge_id,
    validate_device_command,
    validate_external_id,
    validate_flow_id,
    validate_schedule_id,
)

StateReader = Callable[[], DeviceState | dict[str, Any] | Awaitable[DeviceState | dict[str, Any]]]


def _should_trust_proxy_env(raw_url: str) -> bool:
    host = (urlparse(raw_url).hostname or "").strip().lower()
    if not host or host == "localhost" or host.endswith(".local"):
        return False
    try:
        addr = ipaddress.ip_address(host)
        return not (addr.is_loopback or addr.is_private or addr.is_link_local)
    except ValueError:
        return True
ExecuteCallback = Callable[
    [str, Any],
    DeviceState | dict[str, Any] | Awaitable[DeviceState | dict[str, Any]],
]
CatalogProvider = Callable[
    [],
    Sequence[DeviceDefinition | dict[str, Any]]
    | Awaitable[Sequence[DeviceDefinition | dict[str, Any]]],
]
DynamicExecuteHandler = Callable[
    [ExecuteCommand],
    DeviceState | dict[str, Any] | Awaitable[DeviceState | dict[str, Any]],
]
HealthProvider = Callable[
    [],
    bool | dict[str, Any] | Awaitable[bool | dict[str, Any]],
]
ListSchedulesHandler = Callable[
    [str],
    Sequence[DeviceSchedule | dict[str, Any]]
    | Awaitable[Sequence[DeviceSchedule | dict[str, Any]]],
]
CreateScheduleHandler = Callable[
    [str, DeviceScheduleCreate],
    DeviceSchedule | dict[str, Any] | Awaitable[DeviceSchedule | dict[str, Any]],
]
UpdateScheduleHandler = Callable[
    [str, str, DeviceScheduleUpdate],
    DeviceSchedule | dict[str, Any] | Awaitable[DeviceSchedule | dict[str, Any]],
]
DeleteScheduleHandler = Callable[
    [str, str],
    bool | dict[str, Any] | None | Awaitable[bool | dict[str, Any] | None],
]
ListOnboardingOptionsHandler = Callable[
    [],
    Sequence[OnboardingOption | dict[str, Any]]
    | Awaitable[Sequence[OnboardingOption | dict[str, Any]]],
]
StartOnboardingHandler = Callable[
    [OnboardingStartRequest],
    OnboardingStep | dict[str, Any] | Awaitable[OnboardingStep | dict[str, Any]],
]
SubmitOnboardingHandler = Callable[
    [str, OnboardingSubmitRequest],
    OnboardingStep | dict[str, Any] | Awaitable[OnboardingStep | dict[str, Any]],
]
CancelOnboardingHandler = Callable[
    [str],
    bool | dict[str, Any] | None | Awaitable[bool | dict[str, Any] | None],
]


def verify_secret(candidate: str | None, expected: str) -> bool:
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def extract_bearer_token(auth_header: str | None) -> str | None:
    scheme, _, candidate = (auth_header or "").partition(" ")
    return candidate if scheme.lower() == "bearer" and candidate else None


def _coerce_device_state(raw: DeviceState | dict[str, Any]) -> DeviceState:
    if isinstance(raw, DeviceState):
        return raw
    if isinstance(raw, dict):
        return DeviceState.model_validate(raw)
    raise ValueError("Device callback must return a DeviceState or {'state': ..., 'attributes': ...}")


def _coerce_device_schedule(
    raw: DeviceSchedule | dict[str, Any],
    *,
    bridge_id: str,
    external_id: str,
) -> DeviceSchedule:
    canonical_did = f"{bridge_id}:{external_id}"
    if isinstance(raw, DeviceSchedule):
        if not raw.device_id or raw.device_id == external_id:
            return raw.model_copy(update={"device_id": canonical_did})
        return raw
    if isinstance(raw, dict):
        data = dict(raw)
        raw_did = str(data.get("device_id") or "").strip()
        if not raw_did or raw_did == external_id:
            data["device_id"] = canonical_did
        return DeviceSchedule.model_validate(data)
    raise ValueError("Schedule handler must return a DeviceSchedule or compatible dict")


def _coerce_discovery_hints(
    raw_hints: Sequence[DiscoveryHint | dict[str, Any]] | None,
) -> list[DiscoveryHint]:
    if not raw_hints:
        return []
    return [
        h if isinstance(h, DiscoveryHint) else DiscoveryHint.model_validate(h)
        for h in raw_hints
    ]


def _coerce_onboarding_option(raw: OnboardingOption | dict[str, Any]) -> OnboardingOption:
    if isinstance(raw, OnboardingOption):
        return raw
    if isinstance(raw, dict):
        return OnboardingOption.model_validate(raw)
    raise ValueError("Onboarding options handler must return OnboardingOption or compatible dict")


def _coerce_onboarding_step(raw: OnboardingStep | dict[str, Any]) -> OnboardingStep:
    if isinstance(raw, OnboardingStep):
        return raw
    if isinstance(raw, dict):
        return OnboardingStep.model_validate(raw)
    raise ValueError("Onboarding handler must return OnboardingStep or compatible dict")


@dataclass
class _RegisteredDevice:
    definition: DeviceDefinition
    current_state: str
    current_attributes: dict[str, Any]
    read_state: StateReader | None = None
    execute: ExecuteCallback | None = None


class AegisDeviceBridge:
    """Standalone Open Device Bridge Protocol server & helper SDK."""

    def __init__(
        self,
        *,
        bridge_id: str,
        bridge_token: str,
        display_name: str = "",
        webhook_secret: str = "",
        base_url: str = "http://127.0.0.1:9100",
        core_url: str = "",
        owner_token: str = "",
        heartbeat_interval_seconds: float = 30.0,
        core_transport: httpx.AsyncBaseTransport | None = None,
        catalog_provider: CatalogProvider | None = None,
        execute_handler: DynamicExecuteHandler | None = None,
        health_provider: HealthProvider | None = None,
        supports_schedules: bool | None = None,
        list_schedules_handler: ListSchedulesHandler | None = None,
        create_schedule_handler: CreateScheduleHandler | None = None,
        update_schedule_handler: UpdateScheduleHandler | None = None,
        delete_schedule_handler: DeleteScheduleHandler | None = None,
        supports_onboarding: bool | None = None,
        discovery_hints: Sequence[DiscoveryHint | dict[str, Any]] | None = None,
        list_onboarding_options_handler: ListOnboardingOptionsHandler | None = None,
        start_onboarding_handler: StartOnboardingHandler | None = None,
        submit_onboarding_handler: SubmitOnboardingHandler | None = None,
        cancel_onboarding_handler: CancelOnboardingHandler | None = None,
    ) -> None:
        self.bridge_id = validate_bridge_id(bridge_id)
        clean_token = (bridge_token or "").strip()
        if not clean_token:
            raise ValueError("bridge_token must be a non-empty secret string")
        self._bridge_token = clean_token
        self._webhook_secret = (webhook_secret or "").strip()
        self._owner_token = (owner_token or "").strip()
        self.display_name = display_name.strip() or self.bridge_id
        self.base_url = base_url.strip().rstrip("/")
        self.core_url = core_url.strip().rstrip("/")
        self.heartbeat_interval_seconds = float(heartbeat_interval_seconds)
        self._core_transport = core_transport
        self._online = True
        self._registered_with_core = False
        self._devices: dict[str, _RegisteredDevice] = {}
        self._catalog_provider = catalog_provider
        self._execute_handler = execute_handler
        self._health_provider = health_provider
        self._list_schedules_handler = list_schedules_handler
        self._create_schedule_handler = create_schedule_handler
        self._update_schedule_handler = update_schedule_handler
        self._delete_schedule_handler = delete_schedule_handler
        has_any_sched_handler = any(
            h is not None
            for h in (
                list_schedules_handler,
                create_schedule_handler,
                update_schedule_handler,
                delete_schedule_handler,
            )
        )
        self._supports_schedules = (
            bool(supports_schedules) if supports_schedules is not None else has_any_sched_handler
        )
        self._discovery_hints = _coerce_discovery_hints(discovery_hints)
        self._list_onboarding_options_handler = list_onboarding_options_handler
        self._start_onboarding_handler = start_onboarding_handler
        self._submit_onboarding_handler = submit_onboarding_handler
        self._cancel_onboarding_handler = cancel_onboarding_handler
        has_any_onb_handler = any(
            h is not None
            for h in (
                list_onboarding_options_handler,
                start_onboarding_handler,
                submit_onboarding_handler,
                cancel_onboarding_handler,
            )
        )
        self._supports_onboarding = (
            bool(supports_onboarding) if supports_onboarding is not None else has_any_onb_handler
        )
        self.app = self._build_app()

    def __repr__(self) -> str:
        wh_flag = "'***REDACTED***'" if self._webhook_secret else "None"
        ow_flag = "'***REDACTED***'" if self._owner_token else "None"
        return (
            f"AegisDeviceBridge(bridge_id={self.bridge_id!r}, display_name={self.display_name!r}, "
            f"base_url={self.base_url!r}, bridge_token='***REDACTED***', "
            f"webhook_secret={wh_flag}, owner_token={ow_flag})"
        )

    @property
    def online(self) -> bool:
        return self._online

    @property
    def supports_schedules(self) -> bool:
        return self._supports_schedules

    @property
    def supports_onboarding(self) -> bool:
        return self._supports_onboarding

    @property
    def discovery_hints(self) -> list[DiscoveryHint]:
        return list(self._discovery_hints)

    def _serialized_discovery_hints(self) -> list[dict[str, Any]]:
        return [h.model_dump() for h in self._discovery_hints]

    def set_online(self, is_online: bool) -> None:
        self._online = bool(is_online)

    def _require_online(self) -> None:
        if not self._online:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Device Bridge '{self.bridge_id}' is currently offline",
            )

    def add_device(
        self,
        definition: DeviceDefinition,
        *,
        read_state: StateReader | None = None,
        execute: ExecuteCallback | None = None,
    ) -> DeviceDefinition:
        if definition.external_id in self._devices:
            raise ValueError(
                f"Connected Device '{definition.external_id}' is already registered on bridge '{self.bridge_id}'"
            )
        if definition.control_type == "sensor" and execute is not None:
            raise ValueError(
                f"Read-only sensor '{definition.external_id}' cannot register an execute handler"
            )
        self._devices[definition.external_id] = _RegisteredDevice(
            definition=definition,
            current_state=definition.state,
            current_attributes=dict(definition.attributes),
            read_state=read_state,
            execute=execute,
        )
        return definition

    def device(
        self,
        *,
        external_id: str,
        name: str,
        control_type: ControlType,
        risk_tier: RiskTier | str = "low",
        area: str = "",
        state: str = "unknown",
        attributes: dict[str, Any] | None = None,
        min_value: int | float | None = None,
        max_value: int | float | None = None,
        step: int | float | None = None,
        unit: str | None = None,
        read_state: StateReader | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        attrs = dict(attributes or {})
        if min_value is not None:
            attrs.setdefault("min", min_value)
        if max_value is not None:
            attrs.setdefault("max", max_value)
        if step is not None:
            attrs.setdefault("step", step)
        if unit is not None:
            attrs.setdefault("unit", unit)

        definition = DeviceDefinition(
            external_id=external_id,
            name=name,
            area=area,
            control_type=control_type,
            risk_tier=risk_tier,  # type: ignore[arg-type]
            state=state,
            attributes=attrs,
        )

        def _decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            if definition.control_type == "sensor":
                self.add_device(definition, read_state=fn)
            else:
                self.add_device(definition, read_state=read_state, execute=fn)
            return fn

        return _decorator

    def has_valid_bearer_token(self, request: Request) -> bool:
        return verify_secret(
            extract_bearer_token(request.headers.get("Authorization")),
            self._bridge_token,
        )

    def _verify_bearer_token(self, request: Request) -> None:
        if not self.has_valid_bearer_token(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid Authorization Bearer header",
            )

    async def list_devices(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for entry in self._devices.values():
            if entry.read_state is not None:
                raw = entry.read_state()
                if inspect.isawaitable(raw):
                    raw = await raw
                live = _coerce_device_state(raw)
                entry.current_state = live.state
                entry.current_attributes = dict(entry.definition.attributes)
                entry.current_attributes.update(live.attributes)
            items.append(
                entry.definition.to_catalog_dict(
                    state=entry.current_state,
                    attributes=entry.current_attributes,
                )
            )
        if self._catalog_provider is not None:
            dyn_raw = self._catalog_provider()
            if inspect.isawaitable(dyn_raw):
                dyn_raw = await dyn_raw
            for item in dyn_raw:
                validated = (
                    item
                    if isinstance(item, DeviceDefinition)
                    else DeviceDefinition.model_validate(item)
                )
                items.append(validated.to_catalog_dict())
        return items

    async def execute_action(
        self,
        *,
        external_id: str,
        action: str,
        value: Any = None,
        bridge_id: str | None = None,
        device_id: str | None = None,
    ) -> dict[str, Any]:
        if bridge_id is not None and str(bridge_id).strip() and str(bridge_id).strip() != self.bridge_id:
            raise BridgeActionError(
                f"Mismatched bridge_id '{bridge_id}' for bridge '{self.bridge_id}'"
            )
        clean_ext = validate_external_id(str(external_id or ""))
        clean_action = str(action or "").strip()
        if clean_action not in VALID_CONNECTED_DEVICE_ACTIONS:
            raise BridgeActionError(f"Unsupported action '{action}'")
        if clean_action == "set_value" and (value is None or isinstance(value, bool)):
            raise BridgeActionError("Action 'set_value' requires a non-null non-boolean value")

        if clean_ext in self._devices:
            entry = self._devices[clean_ext]
            exec_value = validate_device_command(entry.definition, clean_action, value)
            if entry.execute is None:
                raise BridgeActionError(f"Device '{clean_ext}' has no execute handler configured")
            raw_res = entry.execute(clean_action, exec_value)
            if inspect.isawaitable(raw_res):
                raw_res = await raw_res
            new_state = _coerce_device_state(raw_res)
            merged_attrs = dict(entry.current_attributes)
            merged_attrs.update(new_state.attributes)
            entry.current_state = new_state.state
            entry.current_attributes = merged_attrs
            return {
                "external_id": clean_ext,
                "state": entry.current_state,
                "attributes": dict(entry.current_attributes),
            }

        if self._execute_handler is not None:
            canonical_did = (
                str(device_id).strip()
                if device_id and str(device_id).strip()
                else f"{self.bridge_id}:{clean_ext}"
            )
            cmd = ExecuteCommand(
                bridge_id=self.bridge_id,
                device_id=canonical_did,
                external_id=clean_ext,
                action=clean_action,  # type: ignore[arg-type]
                value=value,
            )
            raw_res = self._execute_handler(cmd)
            if inspect.isawaitable(raw_res):
                raw_res = await raw_res
            dyn_state = _coerce_device_state(raw_res)
            return {
                "external_id": clean_ext,
                "state": dyn_state.state,
                "attributes": dict(dyn_state.attributes),
            }

        raise DeviceNotFoundError(f"Connected Device '{clean_ext}' not found on bridge '{self.bridge_id}'")

    def _check_static_device_for_schedule(self, clean_ext: str) -> _RegisteredDevice | None:
        if clean_ext in self._devices:
            return self._devices[clean_ext]
        if self._catalog_provider is None:
            raise DeviceNotFoundError(
                f"Connected Device '{clean_ext}' not found on bridge '{self.bridge_id}'"
            )
        return None

    async def list_schedules(self, external_id: str) -> list[dict[str, Any]]:
        if not self._supports_schedules or self._list_schedules_handler is None:
            raise NotImplementedError(
                f"Device Bridge '{self.bridge_id}' does not support Device Schedules"
            )
        clean_ext = validate_external_id(str(external_id or ""))
        self._check_static_device_for_schedule(clean_ext)
        raw = self._list_schedules_handler(clean_ext)
        if inspect.isawaitable(raw):
            raw = await raw
        return [
            _coerce_device_schedule(
                item,
                bridge_id=self.bridge_id,
                external_id=clean_ext,
            ).model_dump()
            for item in raw
        ]

    async def create_schedule(
        self,
        external_id: str,
        payload: DeviceScheduleCreate,
    ) -> dict[str, Any]:
        if not self._supports_schedules or self._create_schedule_handler is None:
            raise NotImplementedError(
                f"Device Bridge '{self.bridge_id}' does not support Device Schedules"
            )
        clean_ext = validate_external_id(str(external_id or ""))
        entry = self._check_static_device_for_schedule(clean_ext)
        effective_payload = payload
        if entry is not None:
            validated_val = validate_device_command(
                entry.definition,
                payload.action,
                payload.value,
            )
            if payload.action == "set_value":
                effective_payload = payload.model_copy(update={"value": validated_val})
        raw = self._create_schedule_handler(clean_ext, effective_payload)
        if inspect.isawaitable(raw):
            raw = await raw
        return _coerce_device_schedule(
            raw,
            bridge_id=self.bridge_id,
            external_id=clean_ext,
        ).model_dump()

    async def update_schedule(
        self,
        external_id: str,
        schedule_id: str,
        payload: DeviceScheduleUpdate,
    ) -> dict[str, Any]:
        if not self._supports_schedules or self._update_schedule_handler is None:
            raise NotImplementedError(
                f"Device Bridge '{self.bridge_id}' does not support Device Schedules"
            )
        clean_ext = validate_external_id(str(external_id or ""))
        clean_sid = validate_schedule_id(str(schedule_id or ""))
        entry = self._check_static_device_for_schedule(clean_ext)
        effective_payload = payload
        if entry is not None:
            if entry.definition.control_type == "sensor":
                raise BridgeActionError(
                    f"Read-only sensor '{clean_ext}' does not accept Device Schedules"
                )
            if payload.action is not None:
                validated_val = validate_device_command(
                    entry.definition,
                    payload.action,
                    payload.value,
                )
                if payload.action == "set_value":
                    effective_payload = payload.model_copy(update={"value": validated_val})
        raw = self._update_schedule_handler(clean_ext, clean_sid, effective_payload)
        if inspect.isawaitable(raw):
            raw = await raw
        return _coerce_device_schedule(
            raw,
            bridge_id=self.bridge_id,
            external_id=clean_ext,
        ).model_dump()

    async def delete_schedule(self, external_id: str, schedule_id: str) -> dict[str, Any]:
        if not self._supports_schedules or self._delete_schedule_handler is None:
            raise NotImplementedError(
                f"Device Bridge '{self.bridge_id}' does not support Device Schedules"
            )
        clean_ext = validate_external_id(str(external_id or ""))
        clean_sid = validate_schedule_id(str(schedule_id or ""))
        self._check_static_device_for_schedule(clean_ext)
        raw = self._delete_schedule_handler(clean_ext, clean_sid)
        if inspect.isawaitable(raw):
            raw = await raw
        if raw is False:
            raise ScheduleNotFoundError(
                f"Device Schedule '{clean_sid}' not found on '{clean_ext}'"
            )
        return {
            "status": "ok",
            "deleted": True,
            "schedule_id": clean_sid,
            "device_id": f"{self.bridge_id}:{clean_ext}",
        }

    async def list_onboarding_options(self) -> list[dict[str, Any]]:
        if not self._supports_onboarding or self._list_onboarding_options_handler is None:
            raise NotImplementedError(
                f"Device Bridge '{self.bridge_id}' does not support Device Onboarding"
            )
        raw = self._list_onboarding_options_handler()
        if inspect.isawaitable(raw):
            raw = await raw
        return [_coerce_onboarding_option(item).model_dump() for item in raw]

    async def start_onboarding(self, payload: OnboardingStartRequest) -> dict[str, Any]:
        if not self._supports_onboarding or self._start_onboarding_handler is None:
            raise NotImplementedError(
                f"Device Bridge '{self.bridge_id}' does not support Device Onboarding"
            )
        raw = self._start_onboarding_handler(payload)
        if inspect.isawaitable(raw):
            raw = await raw
        return _coerce_onboarding_step(raw).model_dump()

    async def submit_onboarding(
        self,
        flow_id: str,
        payload: OnboardingSubmitRequest,
    ) -> dict[str, Any]:
        if not self._supports_onboarding or self._submit_onboarding_handler is None:
            raise NotImplementedError(
                f"Device Bridge '{self.bridge_id}' does not support Device Onboarding"
            )
        clean_fid = validate_flow_id(str(flow_id or ""))
        raw = self._submit_onboarding_handler(clean_fid, payload)
        if inspect.isawaitable(raw):
            raw = await raw
        return _coerce_onboarding_step(raw).model_dump()

    async def cancel_onboarding(self, flow_id: str) -> dict[str, Any]:
        if not self._supports_onboarding or self._cancel_onboarding_handler is None:
            raise NotImplementedError(
                f"Device Bridge '{self.bridge_id}' does not support Device Onboarding"
            )
        clean_fid = validate_flow_id(str(flow_id or ""))
        raw = self._cancel_onboarding_handler(clean_fid)
        if inspect.isawaitable(raw):
            raw = await raw
        if raw is False:
            raise OnboardingFlowNotFoundError(
                f"Onboarding flow '{clean_fid}' not found on bridge '{self.bridge_id}'"
            )
        return {
            "status": "ok",
            "cancelled": True,
            "flow_id": clean_fid,
        }

    def _resolve_core_url(self, core_url: str | None) -> str:
        clean = (core_url if core_url is not None else self.core_url).strip().rstrip("/")
        if not clean.startswith(("http://", "https://")):
            raise ValueError("core_url must start with http:// or https://")
        return clean

    async def register_with_core(
        self,
        *,
        owner_token: str | None = None,
        core_url: str | None = None,
        base_url: str | None = None,
        sync: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 6.0,
    ) -> dict[str, Any]:
        clean_owner = (owner_token if owner_token is not None else self._owner_token).strip()
        if not clean_owner:
            raise ValueError("owner_token must be a non-empty Bearer token")
        clean_core = self._resolve_core_url(core_url)
        clean_base = (base_url if base_url is not None else self.base_url).strip().rstrip("/")
        if not clean_base.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")

        payload: dict[str, Any] = {
            "bridge_id": self.bridge_id,
            "display_name": self.display_name,
            "base_url": clean_base,
            "bridge_token": self._bridge_token,
            "webhook_secret": self._webhook_secret or None,
            "is_enabled": True,
            "supports_schedules": self.supports_schedules,
            "supports_onboarding": self.supports_onboarding,
            "discovery_hints": self._serialized_discovery_hints(),
            "devices": await self.list_devices(),
        }

        headers = {"Authorization": f"Bearer {clean_owner}"}
        tx = transport if transport is not None else self._core_transport
        try:
            async with httpx.AsyncClient(
                transport=tx,
                timeout=timeout,
                trust_env=_should_trust_proxy_env(clean_core),
            ) as client:
                reg_resp = await client.post(
                    f"{clean_core}/api/v1/owner/bridges",
                    headers=headers,
                    json=payload,
                )
                if reg_resp.status_code >= 400:
                    raise RuntimeError(
                        f"Assistant Core bridge registration rejected with HTTP {reg_resp.status_code}"
                    )
                result: dict[str, Any] = reg_resp.json() if reg_resp.content else {}
                if sync:
                    sync_resp = await client.post(
                        f"{clean_core}/api/v1/owner/bridges/{self.bridge_id}/sync",
                        headers=headers,
                    )
                    if sync_resp.status_code >= 400:
                        raise RuntimeError(
                            f"Assistant Core bridge sync rejected with HTTP {sync_resp.status_code}"
                        )
                    if sync_resp.content:
                        sync_data = sync_resp.json()
                        if isinstance(sync_data, dict):
                            result.update(sync_data)
                self._registered_with_core = True
                return result
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Failed to register bridge '{self.bridge_id}' with Assistant Core"
            ) from exc

    async def heartbeat_once(
        self,
        *,
        owner_token: str | None = None,
        core_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 6.0,
    ) -> dict[str, Any]:
        clean_owner = (owner_token if owner_token is not None else self._owner_token).strip()
        if not clean_owner:
            raise ValueError("owner_token must be a non-empty Bearer token")
        clean_core = self._resolve_core_url(core_url)
        tx = transport if transport is not None else self._core_transport
        try:
            async with httpx.AsyncClient(
                transport=tx,
                timeout=timeout,
                trust_env=_should_trust_proxy_env(clean_core),
            ) as client:
                resp = await client.post(
                    f"{clean_core}/api/v1/owner/bridges/{self.bridge_id}/health",
                    headers={"Authorization": f"Bearer {clean_owner}"},
                )
                if resp.status_code >= 400:
                    raise RuntimeError(
                        f"Assistant Core bridge heartbeat rejected with HTTP {resp.status_code}"
                    )
                return resp.json() if resp.content else {"status": "ok"}
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Failed to report heartbeat for bridge '{self.bridge_id}' to Assistant Core"
            ) from exc

    async def _run_heartbeat_loop(self) -> None:
        # shortcut: fixed-interval retry without backoff, upgrade to jittered backoff on lossy WAN links
        while True:
            try:
                if not self._registered_with_core:
                    await self.register_with_core(sync=False)
                await self.heartbeat_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(self.heartbeat_interval_seconds)

    async def emit_alert(
        self,
        *,
        device_id: str,
        title: str,
        message: str = "",
        severity: AlertSeverity | str = "info",
        state: str | None = None,
        attributes: dict[str, Any] | None = None,
        core_url: str | None = None,
        webhook_secret: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 6.0,
    ) -> dict[str, Any]:
        clean_dev = (device_id or "").strip()
        if not clean_dev:
            raise ValueError("device_id must be non-empty")
        clean_title = (title or "").strip()
        if not clean_title or len(clean_title) > 240:
            raise ValueError("Alert title must be 1..240 non-whitespace characters")
        clean_sev = str(severity or "").strip().lower()
        if clean_sev not in VALID_ALERT_SEVERITIES:
            raise ValueError(
                f"Invalid alert severity '{severity}': expected one of {sorted(VALID_ALERT_SEVERITIES)}"
            )
        secret = (webhook_secret if webhook_secret is not None else self._webhook_secret).strip()
        if not secret:
            raise ValueError("webhook_secret is required to emit bridge alerts")
        clean_core = self._resolve_core_url(core_url)

        prefix = f"{self.bridge_id}:"
        ext_key = clean_dev[len(prefix) :] if clean_dev.startswith(prefix) else clean_dev
        if ext_key in self._devices and self._devices[ext_key].read_state is None:
            entry = self._devices[ext_key]
            if state is not None and state.strip():
                entry.current_state = state.strip()
            if attributes is not None:
                entry.current_attributes.update(attributes)

        payload: dict[str, Any] = {
            "device_id": clean_dev,
            "severity": clean_sev,
            "title": clean_title,
            "message": (message or "").strip(),
            "state": state.strip() if isinstance(state, str) and state.strip() else None,
            "attributes": dict(attributes) if attributes is not None else {},
        }
        tx = transport if transport is not None else self._core_transport
        try:
            async with httpx.AsyncClient(
                transport=tx,
                timeout=timeout,
                trust_env=_should_trust_proxy_env(clean_core),
            ) as client:
                resp = await client.post(
                    f"{clean_core}/api/v1/bridges/{self.bridge_id}/webhook",
                    headers={"X-Bridge-Webhook-Secret": secret},
                    json=payload,
                )
                if resp.status_code >= 400:
                    raise RuntimeError(
                        f"Assistant Core alert webhook rejected with HTTP {resp.status_code}"
                    )
                return resp.json() if resp.content else {"status": "ok"}
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Failed to emit bridge alert for '{clean_dev}' to Assistant Core"
            ) from exc

    def _build_app(self) -> FastAPI:
        @contextlib.asynccontextmanager
        async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
            hb_task: asyncio.Task[None] | None = None
            if self.core_url and self._owner_token and self.heartbeat_interval_seconds > 0:
                hb_task = asyncio.create_task(self._run_heartbeat_loop())
            try:
                yield
            finally:
                if hb_task is not None:
                    hb_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await hb_task

        app = FastAPI(
            title=f"Aegis Device Bridge ({self.bridge_id})",
            docs_url=None,
            redoc_url=None,
            lifespan=_lifespan,
        )

        @app.exception_handler(RequestValidationError)
        async def _handle_validation_error(
            _request: Request,
            _exc: RequestValidationError,
        ) -> JSONResponse:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"detail": "Invalid request payload"},
            )

        auth_dep = Depends(self._verify_bearer_token)

        @app.get("/health", dependencies=[auth_dep])
        async def _health() -> Any:
            online = self._online
            count = len(self._devices)
            supports_sched = self._supports_schedules
            supports_onb = self._supports_onboarding
            hints = self._serialized_discovery_hints()
            if online and self._health_provider is not None:
                raw_h = self._health_provider()
                if inspect.isawaitable(raw_h):
                    raw_h = await raw_h
                if isinstance(raw_h, dict):
                    online = bool(raw_h.get("online", True))
                    if "device_count" in raw_h:
                        count = int(raw_h["device_count"])
                    if "supports_schedules" in raw_h:
                        supports_sched = bool(raw_h["supports_schedules"])
                    if "supports_onboarding" in raw_h:
                        supports_onb = bool(raw_h["supports_onboarding"])
                    if "discovery_hints" in raw_h and isinstance(raw_h["discovery_hints"], list):
                        hints = [h.model_dump() for h in _coerce_discovery_hints(raw_h["discovery_hints"])]
                else:
                    online = bool(raw_h)
            elif online and self._catalog_provider is not None:
                try:
                    count = len(await self.list_devices())
                except Exception:
                    online = False

            if not online:
                return JSONResponse(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    content={
                        "status": "offline",
                        "bridge_id": self.bridge_id,
                        "online": False,
                        "device_count": count,
                        "supports_schedules": supports_sched,
                        "supports_onboarding": supports_onb,
                        "discovery_hints": hints,
                    },
                )
            return {
                "status": "ok",
                "bridge_id": self.bridge_id,
                "online": True,
                "device_count": count,
                "supports_schedules": supports_sched,
                "supports_onboarding": supports_onb,
                "discovery_hints": hints,
            }

        @app.get("/devices", dependencies=[auth_dep])
        async def _devices() -> dict[str, Any]:
            self._require_online()
            return {
                "devices": await self.list_devices(),
                "supports_schedules": self.supports_schedules,
                "supports_onboarding": self.supports_onboarding,
                "discovery_hints": self._serialized_discovery_hints(),
            }

        @app.post("/execute", dependencies=[auth_dep])
        async def _execute(payload: ExecuteRequest) -> dict[str, Any]:
            self._require_online()
            try:
                device_result = await self.execute_action(
                    external_id=payload.external_id,
                    action=payload.action,
                    value=payload.value,
                    bridge_id=payload.bridge_id,
                    device_id=payload.device_id,
                )
            except DeviceNotFoundError as exc:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
            except (BridgeActionError, ValueError) as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
            return {"status": "ok", "device": device_result}

        async def _run_schedule_op(op: Callable[[], Awaitable[Any]]) -> Any:
            self._require_online()
            try:
                return await op()
            except NotImplementedError as exc:
                raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
            except (DeviceNotFoundError, ScheduleNotFoundError) as exc:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
            except (BridgeActionError, ValueError) as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        @app.get("/devices/{external_id}/schedules", dependencies=[auth_dep])
        async def _list_schedules(external_id: str) -> dict[str, Any]:
            items = await _run_schedule_op(lambda: self.list_schedules(external_id))
            clean_ext = external_id.strip()
            return {
                "device_id": f"{self.bridge_id}:{clean_ext}",
                "external_id": clean_ext,
                "schedules": items,
            }

        @app.post(
            "/devices/{external_id}/schedules",
            status_code=status.HTTP_201_CREATED,
            dependencies=[auth_dep],
        )
        async def _create_schedule(external_id: str, payload: DeviceScheduleCreate) -> dict[str, Any]:
            created = await _run_schedule_op(lambda: self.create_schedule(external_id, payload))
            return {"status": "ok", "schedule": created}

        @app.patch("/devices/{external_id}/schedules/{schedule_id}", dependencies=[auth_dep])
        async def _update_schedule(
            external_id: str,
            schedule_id: str,
            payload: DeviceScheduleUpdate,
        ) -> dict[str, Any]:
            updated = await _run_schedule_op(
                lambda: self.update_schedule(external_id, schedule_id, payload)
            )
            return {"status": "ok", "schedule": updated}

        @app.delete("/devices/{external_id}/schedules/{schedule_id}", dependencies=[auth_dep])
        async def _delete_schedule(external_id: str, schedule_id: str) -> dict[str, Any]:
            return await _run_schedule_op(lambda: self.delete_schedule(external_id, schedule_id))

        async def _run_onboarding_op(op: Callable[[], Awaitable[Any]]) -> Any:
            self._require_online()
            try:
                return await op()
            except NotImplementedError as exc:
                raise HTTPException(
                    status_code=status.HTTP_501_NOT_IMPLEMENTED,
                    detail=str(exc),
                ) from exc
            except (OnboardingFlowNotFoundError, LookupError) as exc:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
            except (BridgeActionError, ValueError) as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        @app.get("/onboarding/options", dependencies=[auth_dep])
        async def _list_onboarding_options() -> dict[str, Any]:
            options = await _run_onboarding_op(self.list_onboarding_options)
            return {
                "bridge_id": self.bridge_id,
                "supports_onboarding": self.supports_onboarding,
                "discovery_hints": self._serialized_discovery_hints(),
                "options": options,
            }

        @app.post("/onboarding/flows", dependencies=[auth_dep])
        async def _start_onboarding(payload: OnboardingStartRequest) -> dict[str, Any]:
            step = await _run_onboarding_op(lambda: self.start_onboarding(payload))
            return {"status": "ok", "step": step}

        @app.post("/onboarding/flows/{flow_id}", dependencies=[auth_dep])
        async def _submit_onboarding(
            flow_id: str,
            payload: OnboardingSubmitRequest,
        ) -> dict[str, Any]:
            step = await _run_onboarding_op(lambda: self.submit_onboarding(flow_id, payload))
            return {"status": "ok", "step": step}

        @app.delete("/onboarding/flows/{flow_id}", dependencies=[auth_dep])
        async def _cancel_onboarding(flow_id: str) -> dict[str, Any]:
            return await _run_onboarding_op(lambda: self.cancel_onboarding(flow_id))

        return app

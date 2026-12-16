from __future__ import annotations

import hmac
import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse

from bridges.sdk.models import (
    VALID_ALERT_SEVERITIES,
    VALID_DEVICE_ACTIONS,
    AlertSeverity,
    BridgeActionError,
    ControlType,
    DeviceAction,
    DeviceDefinition,
    DeviceNotFoundError,
    DeviceState,
    ExecuteCommand,
    RiskTier,
    coerce_finite_number,
    validate_bridge_id,
    validate_external_id,
)

StateReader = Callable[[], DeviceState | dict[str, Any] | Awaitable[DeviceState | dict[str, Any]]]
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

_ALLOWED_ACTIONS_BY_CONTROL: dict[str, frozenset[str]] = {
    "sensor": frozenset(),
    "toggle": frozenset({"turn_on", "turn_off"}),
    "slider": frozenset({"set_value", "turn_on", "turn_off"}),
    "button": frozenset({"trigger", "turn_on"}),
}


def _coerce_device_state(raw: DeviceState | dict[str, Any]) -> DeviceState:
    if isinstance(raw, DeviceState):
        return raw
    if isinstance(raw, dict):
        return DeviceState.model_validate(raw)
    raise ValueError("Device callback must return a DeviceState or {'state': ..., 'attributes': ...}")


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
        catalog_provider: CatalogProvider | None = None,
        execute_handler: DynamicExecuteHandler | None = None,
        health_provider: HealthProvider | None = None,
    ) -> None:
        self.bridge_id = validate_bridge_id(bridge_id)
        clean_token = (bridge_token or "").strip()
        if not clean_token:
            raise ValueError("bridge_token must be a non-empty secret string")
        self._bridge_token = clean_token
        self._webhook_secret = (webhook_secret or "").strip()
        self.display_name = display_name.strip() or self.bridge_id
        self.base_url = base_url.strip().rstrip("/")
        self.core_url = core_url.strip().rstrip("/")
        self._online = True
        self._devices: dict[str, _RegisteredDevice] = {}
        self._catalog_provider = catalog_provider
        self._execute_handler = execute_handler
        self._health_provider = health_provider
        self.app = self._build_app()

    def __repr__(self) -> str:
        wh_flag = "***REDACTED***" if self._webhook_secret else "None"
        return (
            f"AegisDeviceBridge(bridge_id={self.bridge_id!r}, display_name={self.display_name!r}, "
            f"base_url={self.base_url!r}, bridge_token='***REDACTED***', webhook_secret={wh_flag})"
        )

    @property
    def online(self) -> bool:
        return self._online

    def set_online(self, is_online: bool) -> None:
        self._online = bool(is_online)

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

    def _verify_bearer_token(self, request: Request) -> None:
        auth_header = request.headers.get("Authorization") or ""
        scheme, _, candidate = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not candidate:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid Authorization Bearer header",
            )
        if not hmac.compare_digest(
            candidate.encode("utf-8"),
            self._bridge_token.encode("utf-8"),
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid bridge token",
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
        if clean_action not in VALID_DEVICE_ACTIONS:
            raise BridgeActionError(f"Unsupported action '{action}'")
        if clean_action == "set_value" and (value is None or isinstance(value, bool)):
            raise BridgeActionError("Action 'set_value' requires a non-null non-boolean value")

        if clean_ext in self._devices:
            entry = self._devices[clean_ext]
            ctrl = entry.definition.control_type
            if ctrl == "sensor":
                raise BridgeActionError(
                    f"Read-only sensor '{clean_ext}' does not accept control actions"
                )
            if clean_action not in _ALLOWED_ACTIONS_BY_CONTROL[ctrl]:
                raise BridgeActionError(
                    f"Action '{clean_action}' is not valid for control_type='{ctrl}'"
                )
            exec_value: Any = value
            if ctrl == "slider" and clean_action == "set_value":
                num_val = coerce_finite_number(value)
                min_v = float(entry.definition.attributes["min"])
                max_v = float(entry.definition.attributes["max"])
                if not (min_v <= float(num_val) <= max_v):
                    raise BridgeActionError(
                        f"Value {num_val} outside slider bounds [{min_v}, {max_v}]"
                    )
                exec_value = num_val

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

    def _resolve_core_url(self, core_url: str | None) -> str:
        clean = (core_url if core_url is not None else self.core_url).strip().rstrip("/")
        if not clean.startswith(("http://", "https://")):
            raise ValueError("core_url must start with http:// or https://")
        return clean

    async def register_with_core(
        self,
        *,
        owner_token: str,
        core_url: str | None = None,
        base_url: str | None = None,
        include_devices: bool = True,
        sync: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 6.0,
    ) -> dict[str, Any]:
        clean_owner = (owner_token or "").strip()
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
        }
        if include_devices:
            payload["devices"] = await self.list_devices()

        headers = {"Authorization": f"Bearer {clean_owner}"}
        try:
            async with httpx.AsyncClient(transport=transport, timeout=timeout) as client:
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
                return result
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Failed to register bridge '{self.bridge_id}' with Assistant Core"
            ) from exc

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
        try:
            async with httpx.AsyncClient(transport=transport, timeout=timeout) as client:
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
        app = FastAPI(title=f"Aegis Device Bridge ({self.bridge_id})", docs_url=None, redoc_url=None)
        auth_dep = Depends(self._verify_bearer_token)

        @app.get("/health", dependencies=[auth_dep])
        async def _health() -> Any:
            online = self._online
            count = len(self._devices)
            if online and self._health_provider is not None:
                raw_h = self._health_provider()
                if inspect.isawaitable(raw_h):
                    raw_h = await raw_h
                if isinstance(raw_h, dict):
                    online = bool(raw_h.get("online", True))
                    if "device_count" in raw_h:
                        count = int(raw_h["device_count"])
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
                    },
                )
            return {
                "status": "ok",
                "bridge_id": self.bridge_id,
                "online": True,
                "device_count": count,
            }

        @app.get("/devices", dependencies=[auth_dep])
        async def _devices() -> dict[str, Any]:
            return {"devices": await self.list_devices()}

        @app.post("/execute", dependencies=[auth_dep])
        async def _execute(request: Request) -> dict[str, Any]:
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid JSON payload",
                ) from exc
            if not isinstance(body, dict):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Execute payload must be a JSON object",
                )
            try:
                device_result = await self.execute_action(
                    external_id=str(body.get("external_id") or ""),
                    action=str(body.get("action") or ""),
                    value=body.get("value"),
                    bridge_id=body.get("bridge_id"),
                    device_id=body.get("device_id"),
                )
            except DeviceNotFoundError as exc:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
            except (BridgeActionError, ValueError) as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
            return {"status": "ok", "device": device_result}

        return app

from __future__ import annotations

import hmac
import json
from typing import Any

from urllib.parse import urlparse

import httpx
from fastapi import Depends, HTTPException, Request, status

from bridges.sdk import (
    AegisDeviceBridge,
    AlertSeverity,
    BridgeActionError,
    ControlType,
    DeviceDefinition,
    DeviceNotFoundError,
    DeviceState,
    ExecuteCommand,
    RiskTier,
    validate_external_id,
)
from bridges.sdk.models import (
    EXTERNAL_ID_PATTERN,
    VALID_ALERT_SEVERITIES,
    coerce_finite_number,
    is_real_number,
)

_TOGGLE_DOMAINS: frozenset[str] = frozenset({"light", "switch", "fan", "input_boolean"})
_SLIDER_DOMAINS: frozenset[str] = frozenset({"climate", "cover", "number", "input_number"})
_SENSOR_DOMAINS: frozenset[str] = frozenset({"sensor", "binary_sensor"})
_BUTTON_DOMAINS: frozenset[str] = frozenset({"scene", "script", "button"})
_SECURITY_TOGGLE_DOMAINS: frozenset[str] = frozenset({"lock", "alarm_control_panel"})
_SUPPORTED_DOMAINS: frozenset[str] = (
    _TOGGLE_DOMAINS
    | _SLIDER_DOMAINS
    | _SENSOR_DOMAINS
    | _BUTTON_DOMAINS
    | _SECURITY_TOGGLE_DOMAINS
)
_HIGH_RISK_COVER_CLASSES: frozenset[str] = frozenset({"garage", "gate", "door", "garage_door"})
_HIGH_RISK_SWITCH_CLASSES: frozenset[str] = frozenset(
    {"lock", "garage", "gate", "garage_door", "alarm"}
)
_ALLOWED_ACTIONS_BY_CONTROL: dict[str, frozenset[str]] = {
    "sensor": frozenset(),
    "toggle": frozenset({"turn_on", "turn_off"}),
    "slider": frozenset({"set_value", "turn_on", "turn_off"}),
    "button": frozenset({"trigger", "turn_on"}),
}
_REDACTED_EVENT_ATTR_KEYS: frozenset[str] = frozenset(
    {
        "token",
        "access_token",
        "ha_token",
        "bridge_token",
        "webhook_secret",
        "ha_event_secret",
        "code",
        "password",
        "secret",
        "authorization",
    }
)
_CRITICAL_EVENT_CLASSES: frozenset[str] = frozenset(
    {"moisture", "smoke", "gas", "carbon_monoxide", "safety", "tamper"}
)


def _clamp_number(val: int | float, low: float, high: float) -> int | float:
    if float(val) < low:
        return int(low) if float(low).is_integer() else low
    if float(val) > high:
        return int(high) if float(high).is_integer() else high
    return val


def _parse_optional_number(raw: Any) -> int | float | None:
    if is_real_number(raw):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            num = float(text)
        except ValueError:
            return None
        if is_real_number(num):
            return int(num) if num.is_integer() and "." not in text else num
    return None


class HomeAssistantBridge(AegisDeviceBridge):
    """Standalone Device Bridge connecting Home Assistant to Aegis via Open Device Bridge Protocol."""

    def __init__(
        self,
        *,
        bridge_id: str = "home_assistant",
        display_name: str = "Cầu nối Home Assistant",
        bridge_token: str,
        ha_url: str = "http://127.0.0.1:8123",
        ha_token: str,
        webhook_secret: str = "",
        ha_event_secret: str = "",
        alarm_code: str = "",
        area_overrides: dict[str, str] | None = None,
        base_url: str = "http://127.0.0.1:9120",
        core_url: str = "",
        ha_transport: httpx.AsyncBaseTransport | None = None,
        core_transport: httpx.AsyncBaseTransport | None = None,
        ha_timeout: float = 6.0,
    ) -> None:
        clean_ha_url = (ha_url or "").strip().rstrip("/")
        if not clean_ha_url.startswith(("http://", "https://")):
            raise ValueError("ha_url must start with http:// or https://")
        clean_ha_token = (ha_token or "").strip()
        if not clean_ha_token:
            raise ValueError("ha_token must be a non-empty Home Assistant long-lived access token")

        self.ha_url = clean_ha_url
        self._ha_token = clean_ha_token
        self._ha_event_secret = (ha_event_secret or "").strip()
        self._alarm_code = (alarm_code or "").strip()
        self._area_overrides: dict[str, str] = {
            str(k).strip(): str(v).strip()
            for k, v in (area_overrides or {}).items()
            if str(k).strip() and str(v).strip()
        }
        self._ha_transport = ha_transport
        self._core_transport = core_transport
        self._ha_timeout = float(ha_timeout)

        super().__init__(
            bridge_id=bridge_id,
            display_name=display_name,
            bridge_token=bridge_token,
            webhook_secret=webhook_secret,
            base_url=base_url,
            core_url=core_url,
            catalog_provider=self._discover_catalog,
            execute_handler=self._execute_ha_command,
            health_provider=self._check_ha_health,
        )
        self._register_ha_event_routes()

    def __repr__(self) -> str:
        wh_flag = "'***REDACTED***'" if self._webhook_secret else "None"
        ev_flag = "'***REDACTED***'" if self._ha_event_secret else "None"
        code_flag = "'***REDACTED***'" if self._alarm_code else "None"
        return (
            f"HomeAssistantBridge(bridge_id={self.bridge_id!r}, display_name={self.display_name!r}, "
            f"ha_url={self.ha_url!r}, base_url={self.base_url!r}, "
            f"ha_token='***REDACTED***', bridge_token='***REDACTED***', "
            f"webhook_secret={wh_flag}, ha_event_secret={ev_flag}, alarm_code={code_flag})"
        )

    def _scrub_secrets(self, text: str) -> str:
        scrubbed = str(text or "")
        for secret in (
            self._ha_token,
            self._bridge_token,
            self._webhook_secret,
            self._ha_event_secret,
            self._alarm_code,
        ):
            if secret:
                scrubbed = scrubbed.replace(secret, "***REDACTED***")
        return scrubbed

    def _ha_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._ha_token}",
            "Accept": "application/json",
        }

    def _should_trust_proxy_env(self) -> bool:
        host = (urlparse(self.ha_url).hostname or "").lower()
        return host not in {"127.0.0.1", "localhost", "::1"} and not host.endswith(".local")

    async def _ha_request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        if not self.online:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Home Assistant Bridge is currently offline",
            )
        try:
            async with httpx.AsyncClient(
                transport=self._ha_transport,
                timeout=self._ha_timeout,
                trust_env=self._should_trust_proxy_env(),
            ) as client:
                return await client.request(
                    method,
                    f"{self.ha_url}{path}",
                    headers=self._ha_headers(),
                    json=json_body,
                )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=self._scrub_secrets(f"Home Assistant API unreachable ({method} {path})"),
            ) from exc

    async def _check_ha_health(self) -> dict[str, Any]:
        if not self.online:
            return {"online": False, "device_count": 0}
        try:
            ping = await self._ha_request("GET", "/api/")
            if ping.status_code >= 400:
                return {"online": False, "device_count": 0}
            devices = await self._discover_catalog()
            return {"online": True, "device_count": len(devices)}
        except Exception:
            return {"online": False, "device_count": 0}

    async def _fetch_template_areas(self, entity_ids: list[str]) -> dict[str, str]:
        if not entity_ids:
            return {}
        entries = ", ".join(
            f"{json.dumps(eid)}: {{{{ (area_name({json.dumps(eid)}) or '') | tojson }}}}"
            for eid in entity_ids
        )
        template = "{ " + entries + " }"
        try:
            resp = await self._ha_request("POST", "/api/template", json_body={"template": template})
        except HTTPException:
            return {}
        if resp.status_code != 200 or not resp.text.strip():
            return {}
        try:
            parsed = json.loads(resp.text)
        except ValueError:
            return {}
        if not isinstance(parsed, dict):
            return {}
        return {
            str(k).strip(): str(v).strip()
            for k, v in parsed.items()
            if isinstance(v, str) and v.strip()
        }

    async def _discover_catalog(self) -> list[DeviceDefinition]:
        resp = await self._ha_request("GET", "/api/states")
        if resp.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Home Assistant /api/states returned HTTP {resp.status_code}",
            )
        try:
            raw_states = resp.json()
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Home Assistant /api/states returned invalid JSON",
            ) from exc
        if not isinstance(raw_states, list):
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Home Assistant /api/states must return a JSON list",
            )

        candidates: list[dict[str, Any]] = []
        missing_area_ids: list[str] = []
        for raw in raw_states:
            if not isinstance(raw, dict):
                continue
            eid = str(raw.get("entity_id") or "").strip()
            domain, dot, obj_id = eid.partition(".")
            if not dot or not obj_id or domain not in _SUPPORTED_DOMAINS:
                continue
            if not EXTERNAL_ID_PATTERN.fullmatch(eid):
                continue
            candidates.append(raw)
            attrs = raw.get("attributes") if isinstance(raw.get("attributes"), dict) else {}
            explicit_area = (
                self._area_overrides.get(eid)
                or str(attrs.get("area_name") or attrs.get("area") or "").strip()
            )
            if not explicit_area:
                missing_area_ids.append(eid)

        resolved_areas = await self._fetch_template_areas(missing_area_ids)
        devices: list[DeviceDefinition] = []
        for raw in candidates:
            mapped = self._map_ha_entity(raw, template_areas=resolved_areas)
            if mapped is not None:
                devices.append(mapped)
        return devices

    def _map_ha_entity(
        self,
        raw: dict[str, Any],
        *,
        template_areas: dict[str, str] | None = None,
    ) -> DeviceDefinition | None:
        eid = str(raw.get("entity_id") or "").strip()
        domain, dot, obj_id = eid.partition(".")
        if not dot or not obj_id or domain not in _SUPPORTED_DOMAINS:
            return None
        if not EXTERNAL_ID_PATTERN.fullmatch(eid):
            return None

        ha_attrs = raw.get("attributes")
        attrs_in: dict[str, Any] = ha_attrs if isinstance(ha_attrs, dict) else {}
        clean_state = str(raw.get("state") if raw.get("state") is not None else "unknown").strip() or "unknown"
        device_class = str(attrs_in.get("device_class") or "").strip().lower()

        raw_name = str(attrs_in.get("friendly_name") or "").strip()
        name = (raw_name or obj_id.replace("_", " ").strip().title() or eid)[:160]

        area = (
            self._area_overrides.get(eid)
            or str(attrs_in.get("area_name") or attrs_in.get("area") or "").strip()
            or (template_areas or {}).get(eid, "")
        )[:120]

        risk_tier = self._classify_risk_tier(domain, device_class)
        control_type: ControlType
        out_attrs: dict[str, Any] = {"domain": domain}
        if device_class:
            out_attrs["device_class"] = device_class

        if domain in _TOGGLE_DOMAINS:
            control_type = "toggle"
            out_attrs["value"] = clean_state == "on"
            if is_real_number(attrs_in.get("brightness")):
                out_attrs["brightness"] = attrs_in["brightness"]
            if is_real_number(attrs_in.get("percentage")):
                out_attrs["percentage"] = attrs_in["percentage"]

        elif domain == "climate":
            control_type = "slider"
            min_raw = _parse_optional_number(attrs_in.get("min_temp"))
            max_raw = _parse_optional_number(attrs_in.get("max_temp"))
            step_raw = _parse_optional_number(attrs_in.get("target_temp_step"))
            min_v: int | float = min_raw if min_raw is not None else 16
            max_v: int | float = max_raw if max_raw is not None and float(max_raw) > float(min_v) else float(min_v) + 14
            step_v: int | float = step_raw if step_raw is not None and float(step_raw) > 0 else 1
            unit = str(
                attrs_in.get("unit_of_measurement") or attrs_in.get("temperature_unit") or "°C"
            ).strip() or "°C"

            out_attrs.update(
                {
                    "min": min_v,
                    "max": max_v,
                    "step": step_v,
                    "unit": unit,
                    "hvac_mode": clean_state,
                }
            )
            cur_temp = _parse_optional_number(attrs_in.get("current_temperature"))
            if cur_temp is not None:
                out_attrs["current_temperature"] = cur_temp
            target_temp = _parse_optional_number(attrs_in.get("temperature"))
            if target_temp is not None:
                out_attrs["temperature"] = target_temp
                out_attrs["value"] = _clamp_number(target_temp, float(min_v), float(max_v))
            elif cur_temp is not None:
                out_attrs["value"] = _clamp_number(cur_temp, float(min_v), float(max_v))

        elif domain == "cover":
            pos_num = _parse_optional_number(attrs_in.get("current_position"))
            is_security_cover = device_class in _HIGH_RISK_COVER_CLASSES
            if is_security_cover and pos_num is None:
                control_type = "toggle"
                out_attrs["value"] = clean_state == "open"
            else:
                control_type = "slider"
                inferred_pos = (
                    _clamp_number(pos_num, 0.0, 100.0)
                    if pos_num is not None
                    else (100 if clean_state == "open" else 0)
                )
                out_attrs.update(
                    {
                        "min": 0,
                        "max": 100,
                        "step": 1,
                        "unit": "%",
                        "value": inferred_pos,
                    }
                )

        elif domain in {"number", "input_number"}:
            control_type = "slider"
            min_raw = _parse_optional_number(attrs_in.get("min"))
            max_raw = _parse_optional_number(attrs_in.get("max"))
            step_raw = _parse_optional_number(attrs_in.get("step"))
            min_v = min_raw if min_raw is not None else 0
            max_v = max_raw if max_raw is not None and float(max_raw) > float(min_v) else float(min_v) + 100
            step_v = step_raw if step_raw is not None and float(step_raw) > 0 else 1
            unit = str(attrs_in.get("unit_of_measurement") or "").strip()
            out_attrs.update({"min": min_v, "max": max_v, "step": step_v, "unit": unit})
            cur_num = _parse_optional_number(clean_state)
            if cur_num is not None:
                out_attrs["value"] = _clamp_number(cur_num, float(min_v), float(max_v))

        elif domain in _SENSOR_DOMAINS:
            control_type = "sensor"
            unit = str(attrs_in.get("unit_of_measurement") or "").strip()
            if unit:
                out_attrs["unit"] = unit
            if domain == "binary_sensor":
                out_attrs["value"] = clean_state == "on"
            else:
                num_val = _parse_optional_number(clean_state)
                out_attrs["value"] = num_val if num_val is not None else clean_state

        elif domain in _BUTTON_DOMAINS:
            control_type = "button"

        elif domain == "lock":
            control_type = "toggle"
            out_attrs["locked"] = clean_state == "locked"

        elif domain == "alarm_control_panel":
            control_type = "toggle"
            out_attrs["armed"] = clean_state != "disarmed"

        else:
            return None

        return DeviceDefinition(
            external_id=eid,
            name=name,
            area=area,
            control_type=control_type,
            risk_tier=risk_tier,
            state=clean_state,
            attributes=out_attrs,
        )

    @staticmethod
    def _classify_risk_tier(domain: str, device_class: str) -> RiskTier:
        if domain in _SECURITY_TOGGLE_DOMAINS:
            return "high"
        if domain == "cover" and device_class in _HIGH_RISK_COVER_CLASSES:
            return "high"
        if domain in {"switch", "button"} and device_class in _HIGH_RISK_SWITCH_CLASSES:
            return "high"
        return "low"

    async def _execute_ha_command(self, cmd: ExecuteCommand) -> DeviceState:
        ext_id = cmd.external_id
        domain, dot, obj_id = ext_id.partition(".")
        if not dot or not obj_id or domain not in _SUPPORTED_DOMAINS:
            raise DeviceNotFoundError(f"Home Assistant entity '{ext_id}' not found")

        cur_resp = await self._ha_request("GET", f"/api/states/{ext_id}")
        if cur_resp.status_code == 404:
            raise DeviceNotFoundError(f"Home Assistant entity '{ext_id}' not found")
        if cur_resp.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Home Assistant state lookup failed with HTTP {cur_resp.status_code}",
            )
        try:
            cur_raw = cur_resp.json()
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Home Assistant state lookup returned invalid JSON",
            ) from exc
        if not isinstance(cur_raw, dict):
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Invalid Home Assistant entity state payload",
            )
        cur_def = self._map_ha_entity(cur_raw)
        if cur_def is None:
            raise DeviceNotFoundError(f"Home Assistant entity '{ext_id}' is not supported")

        ctrl = cur_def.control_type
        if ctrl == "sensor":
            raise BridgeActionError(
                f"Read-only Home Assistant sensor '{ext_id}' does not accept control actions"
            )
        if cmd.action not in _ALLOWED_ACTIONS_BY_CONTROL[ctrl]:
            raise BridgeActionError(
                f"Action '{cmd.action}' is not valid for control_type='{ctrl}' on '{ext_id}'"
            )

        num_val: int | float | None = None
        if cmd.action == "set_value":
            num_val = coerce_finite_number(cmd.value)
            min_v = float(cur_def.attributes["min"])
            max_v = float(cur_def.attributes["max"])
            if not (min_v <= float(num_val) <= max_v):
                raise BridgeActionError(
                    f"Value {num_val} outside slider bounds [{min_v}, {max_v}] for '{ext_id}'"
                )

        svc_domain, svc_name, svc_payload = self._translate_service_call(
            domain=domain,
            ext_id=ext_id,
            action=cmd.action,
            num_val=num_val,
            cur_def=cur_def,
        )
        svc_resp = await self._ha_request(
            "POST",
            f"/api/services/{svc_domain}/{svc_name}",
            json_body=svc_payload,
        )
        if svc_resp.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Home Assistant service {svc_domain}/{svc_name} failed with HTTP {svc_resp.status_code}",
            )

        updated_raw: dict[str, Any] | None = None
        refreshed = await self._ha_request("GET", f"/api/states/{ext_id}")
        if refreshed.status_code == 200:
            try:
                cand = refreshed.json()
            except ValueError:
                cand = None
            if isinstance(cand, dict):
                updated_raw = cand
        if updated_raw is None and svc_resp.content:
            try:
                svc_data = svc_resp.json()
            except ValueError:
                svc_data = None
            if isinstance(svc_data, list):
                for item in svc_data:
                    if isinstance(item, dict) and item.get("entity_id") == ext_id:
                        updated_raw = item
                        break
        mapped_next = self._map_ha_entity(updated_raw or cur_raw)
        if mapped_next is None:
            return DeviceState(state=cur_def.state, attributes=cur_def.attributes)
        return DeviceState(state=mapped_next.state, attributes=mapped_next.attributes)

    def _translate_service_call(
        self,
        *,
        domain: str,
        ext_id: str,
        action: str,
        num_val: int | float | None,
        cur_def: DeviceDefinition,
    ) -> tuple[str, str, dict[str, Any]]:
        if domain in _TOGGLE_DOMAINS:
            return domain, action, {"entity_id": ext_id}

        if domain == "climate":
            if action == "set_value":
                return "climate", "set_temperature", {"entity_id": ext_id, "temperature": num_val}
            return "climate", action, {"entity_id": ext_id}

        if domain == "cover":
            if action == "set_value":
                if num_val is None:
                    raise BridgeActionError("Cover 'set_value' requires a numeric position")
                return (
                    "cover",
                    "set_cover_position",
                    {"entity_id": ext_id, "position": int(round(float(num_val)))},
                )
            return (
                "cover",
                "open_cover" if action == "turn_on" else "close_cover",
                {"entity_id": ext_id},
            )

        if domain in {"number", "input_number"}:
            target = (
                num_val
                if action == "set_value"
                else (cur_def.attributes["max"] if action == "turn_on" else cur_def.attributes["min"])
            )
            return domain, "set_value", {"entity_id": ext_id, "value": target}

        if domain in {"scene", "script"}:
            return domain, "turn_on", {"entity_id": ext_id}

        if domain == "button":
            return "button", "press", {"entity_id": ext_id}

        if domain == "lock":
            return "lock", ("lock" if action == "turn_on" else "unlock"), {"entity_id": ext_id}

        if domain == "alarm_control_panel":
            payload: dict[str, Any] = {"entity_id": ext_id}
            if self._alarm_code:
                payload["code"] = self._alarm_code
            svc = "alarm_arm_away" if action == "turn_on" else "alarm_disarm"
            return "alarm_control_panel", svc, payload

        raise BridgeActionError(f"Unsupported Home Assistant domain '{domain}'")

    def _verify_ha_event_auth(self, request: Request) -> None:
        ev_hdr = request.headers.get("X-HA-Event-Secret")
        if ev_hdr is not None:
            if self._ha_event_secret and hmac.compare_digest(
                ev_hdr.encode("utf-8"),
                self._ha_event_secret.encode("utf-8"),
            ):
                return
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid X-HA-Event-Secret header",
            )

        auth_hdr = request.headers.get("Authorization") or ""
        scheme, _, candidate = auth_hdr.partition(" ")
        if (
            scheme.lower() == "bearer"
            and candidate
            and hmac.compare_digest(
                candidate.encode("utf-8"),
                self._bridge_token.encode("utf-8"),
            )
        ):
            return

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Home Assistant event credentials",
        )

    async def forward_ha_event(
        self,
        event: dict[str, Any],
        *,
        core_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        if not isinstance(event, dict):
            raise ValueError("Home Assistant event payload must be a JSON object")
        raw_id = str(event.get("entity_id") or event.get("device_id") or "").strip()
        if not raw_id:
            raise ValueError("Home Assistant event requires 'entity_id'")
        prefix = f"{self.bridge_id}:"
        ext_id = validate_external_id(raw_id[len(prefix) :] if raw_id.startswith(prefix) else raw_id)

        raw_state = event.get("state")
        clean_state = str(raw_state).strip() if raw_state is not None and str(raw_state).strip() else None

        raw_attrs = event.get("attributes")
        safe_attrs: dict[str, Any] = {}
        if isinstance(raw_attrs, dict):
            for k, v in raw_attrs.items():
                key_str = str(k).strip()
                if not key_str or key_str.lower() in _REDACTED_EVENT_ATTR_KEYS:
                    continue
                safe_attrs[key_str] = self._scrub_secrets(v) if isinstance(v, str) else v

        friendly = str(
            event.get("friendly_name")
            or (raw_attrs.get("friendly_name") if isinstance(raw_attrs, dict) else "")
            or ext_id
        ).strip()

        raw_sev = event.get("severity")
        if raw_sev is not None and str(raw_sev).strip():
            sev = str(raw_sev).strip().lower()
            if sev not in VALID_ALERT_SEVERITIES:
                raise ValueError(
                    f"Invalid alert severity '{raw_sev}': expected one of {sorted(VALID_ALERT_SEVERITIES)}"
                )
        else:
            sev = self._infer_event_severity(ext_id, clean_state, safe_attrs)

        title = self._scrub_secrets(
            str(event.get("title") or "").strip() or f"Cảnh báo Home Assistant: {friendly}"
        )[:240]
        raw_msg = str(event.get("message") or "").strip()
        if not raw_msg and clean_state:
            raw_msg = f"Thực thể '{friendly}' chuyển sang trạng thái '{clean_state}'."
        message = self._scrub_secrets(raw_msg)

        return await self.emit_alert(
            device_id=ext_id,
            severity=sev,  # type: ignore[arg-type]
            title=title,
            message=message,
            state=clean_state,
            attributes=safe_attrs,
            core_url=core_url,
            transport=transport if transport is not None else self._core_transport,
        )

    @staticmethod
    def _infer_event_severity(
        ext_id: str,
        clean_state: str | None,
        attrs: dict[str, Any],
    ) -> AlertSeverity:
        domain = ext_id.partition(".")[0]
        dev_cls = str(attrs.get("device_class") or "").strip().lower()
        state_low = (clean_state or "").lower()
        if (
            domain == "alarm_control_panel"
            or state_low in {"triggered", "tamper", "jammed"}
            or dev_cls in _CRITICAL_EVENT_CLASSES
        ):
            return "critical"
        if domain in {"lock", "binary_sensor", "cover"} or state_low in {"open", "unlocked", "problem"}:
            return "warning"
        return "info"

    def _register_ha_event_routes(self) -> None:
        ev_auth = Depends(self._verify_ha_event_auth)

        @self.app.post("/ha/events", dependencies=[ev_auth])
        async def _receive_ha_event(request: Request) -> dict[str, Any]:
            if not self.online:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Home Assistant Bridge is currently offline",
                )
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
                    detail="Event payload must be a JSON object",
                )
            try:
                forwarded = await self.forward_ha_event(body)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=self._scrub_secrets(str(exc)),
                ) from exc
            except RuntimeError as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=self._scrub_secrets(str(exc)),
                ) from exc
            return {"status": "ok", "forwarded": forwarded}


def create_home_assistant_bridge(
    *,
    bridge_id: str = "home_assistant",
    display_name: str = "Cầu nối Home Assistant",
    bridge_token: str,
    ha_url: str = "http://127.0.0.1:8123",
    ha_token: str,
    webhook_secret: str = "",
    ha_event_secret: str = "",
    alarm_code: str = "",
    area_overrides: dict[str, str] | None = None,
    base_url: str = "http://127.0.0.1:9120",
    core_url: str = "",
    ha_transport: httpx.AsyncBaseTransport | None = None,
    core_transport: httpx.AsyncBaseTransport | None = None,
    ha_timeout: float = 6.0,
) -> HomeAssistantBridge:
    return HomeAssistantBridge(
        bridge_id=bridge_id,
        display_name=display_name,
        bridge_token=bridge_token,
        ha_url=ha_url,
        ha_token=ha_token,
        webhook_secret=webhook_secret,
        ha_event_secret=ha_event_secret,
        alarm_code=alarm_code,
        area_overrides=area_overrides,
        base_url=base_url,
        core_url=core_url,
        ha_transport=ha_transport,
        core_transport=core_transport,
        ha_timeout=ha_timeout,
    )

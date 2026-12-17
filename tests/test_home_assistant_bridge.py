from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import bridges.home_assistant as ha_pkg
from bridges.home_assistant import HomeAssistantBridge
from tests._bridge_test_helpers import (
    LateBoundTransport,
    assert_zero_core_imports_in_bridges,
    build_test_core_app,
    chat_completion_response,
    collect_trailing_tool_output,
    make_tool_call,
    register_test_companion_devices,
    tool_calls_response,
)


class MockHomeAssistantServer:
    """In-process stateful mock of Home Assistant's REST API (/api/, /api/states, /api/services, /api/config/automation/config)."""

    def __init__(
        self,
        *,
        expected_token: str = "ha_llat_super_secret_token_2026",
        entities: list[dict[str, Any]] | None = None,
        template_areas: dict[str, str] | None = None,
        automations: dict[str, dict[str, Any]] | None = None,
        discovered_flows: list[dict[str, Any]] | None = None,
    ) -> None:
        self.expected_token = expected_token
        self.available = True
        self.automation_config_error: tuple[int, dict[str, Any]] | None = None
        self.config_flows_error: tuple[int, dict[str, Any]] | None = None
        self.discovered_flows: list[dict[str, Any]] = [
            dict(item) for item in (discovered_flows or [])
        ]
        self.active_flows: dict[str, dict[str, Any]] = {}
        self.flow_handlers: dict[str, Any] = {}
        self.flow_requests: list[tuple[str, str, dict[str, Any] | None]] = []
        self.cancelled_flow_ids: list[str] = []
        self.entities: dict[str, dict[str, Any]] = {
            item["entity_id"]: {
                "entity_id": item["entity_id"],
                "state": item["state"],
                "attributes": dict(item.get("attributes") or {}),
            }
            for item in (entities or self.default_entities())
        }
        self.automations: dict[str, dict[str, Any]] = {}
        for auto_id, cfg in (automations or {}).items():
            self.register_automation(auto_id, cfg, enabled=True)
        self.template_areas = dict(template_areas or {})
        self.service_calls: list[tuple[str, str, dict[str, Any]]] = []
        self.requests: list[tuple[str, str]] = []

    @staticmethod
    def _slugify_alias(alias: str, fallback: str) -> str:
        import re

        slug = re.sub(r"[^a-z0-9]+", "_", alias.lower()).strip("_")
        return slug or fallback

    def register_automation(
        self,
        auto_id: str,
        config: dict[str, Any],
        *,
        enabled: bool = True,
        entity_id: str | None = None,
    ) -> str:
        stored = dict(config)
        stored.setdefault("id", auto_id)
        self.automations[auto_id] = stored
        existing_eid = self._find_automation_entity_id(auto_id)
        if existing_eid is not None:
            eid = existing_eid
            self.entities[eid]["attributes"]["friendly_name"] = str(stored.get("alias") or auto_id)
            self.entities[eid]["state"] = "on" if enabled else "off"
            return eid
        slug = self._slugify_alias(str(stored.get("alias") or ""), auto_id)
        eid = entity_id or f"automation.{slug}"
        suffix = 2
        while eid in self.entities:
            eid = f"automation.{slug}_{suffix}"
            suffix += 1
        self.entities[eid] = {
            "entity_id": eid,
            "state": "on" if enabled else "off",
            "attributes": {
                "id": auto_id,
                "friendly_name": str(stored.get("alias") or auto_id),
                "mode": str(stored.get("mode") or "single"),
            },
        }
        return eid

    def _find_automation_entity_id(self, auto_id: str) -> str | None:
        for eid, ent in self.entities.items():
            if eid.startswith("automation.") and ent.get("attributes", {}).get("id") == auto_id:
                return eid
        return None

    @staticmethod
    def default_entities() -> list[dict[str, Any]]:
        return [
            {
                "entity_id": "light.living_room",
                "state": "off",
                "attributes": {
                    "friendly_name": "Đèn phòng khách",
                    "area_name": "Phòng khách",
                    "brightness": 180,
                },
            },
            {
                "entity_id": "switch.coffee_maker",
                "state": "on",
                "attributes": {
                    "friendly_name": "Ổ cắm máy pha cà phê",
                    "area": "Phòng bếp",
                },
            },
            {
                "entity_id": "fan.bedroom_ceiling",
                "state": "off",
                "attributes": {
                    "friendly_name": "Quạt trần phòng ngủ",
                    "percentage": 0,
                },
            },
            {
                "entity_id": "climate.living_room_ac",
                "state": "cool",
                "attributes": {
                    "friendly_name": "Điều hòa phòng khách",
                    "area_name": "Phòng khách",
                    "min_temp": 16,
                    "max_temp": 30,
                    "target_temp_step": 0.5,
                    "temperature": 25.0,
                    "current_temperature": 27.5,
                    "unit_of_measurement": "°C",
                },
            },
            {
                "entity_id": "cover.living_room_curtain",
                "state": "open",
                "attributes": {
                    "friendly_name": "Rèm cửa sổ phòng khách",
                    "area_name": "Phòng khách",
                    "device_class": "curtain",
                    "current_position": 65,
                },
            },
            {
                "entity_id": "cover.main_garage_door",
                "state": "closed",
                "attributes": {
                    "friendly_name": "Cửa cuốn gara ô tô",
                    "area_name": "Gara",
                    "device_class": "garage",
                },
            },
            {
                "entity_id": "sensor.living_room_temperature",
                "state": "27.5",
                "attributes": {
                    "friendly_name": "Nhiệt độ phòng khách",
                    "area_name": "Phòng khách",
                    "device_class": "temperature",
                    "unit_of_measurement": "°C",
                },
            },
            {
                "entity_id": "binary_sensor.back_door",
                "state": "off",
                "attributes": {
                    "friendly_name": "Cảm biến cửa sau",
                    "area_name": "Sân sau",
                    "device_class": "door",
                },
            },
            {
                "entity_id": "scene.movie_night",
                "state": "scening",
                "attributes": {
                    "friendly_name": "Kịch bản xem phim",
                    "area_name": "Phòng khách",
                },
            },
            {
                "entity_id": "lock.front_door",
                "state": "locked",
                "attributes": {
                    "friendly_name": "Khóa thông minh cửa chính",
                    "area_name": "Sảnh chính",
                },
            },
            {
                "entity_id": "alarm_control_panel.home_security",
                "state": "disarmed",
                "attributes": {
                    "friendly_name": "Hệ thống báo động trung tâm",
                    "area_name": "An ninh",
                    "code_format": "number",
                },
            },
            # Internal HA helper/maintenance domains excluded from default auto-discovery
            {
                "entity_id": "input_boolean.guest_mode",
                "state": "off",
                "attributes": {"friendly_name": "Chế độ đón khách"},
            },
            {
                "entity_id": "number.boiler_target",
                "state": "50",
                "attributes": {"friendly_name": "Ngưỡng nồi hơi", "min": 30, "max": 70, "step": 1},
            },
            {
                "entity_id": "input_number.irrigation_minutes",
                "state": "15",
                "attributes": {"friendly_name": "Phút tưới cây", "min": 0, "max": 60, "step": 5},
            },
            {
                "entity_id": "script.reboot_modem",
                "state": "off",
                "attributes": {"friendly_name": "Khởi động lại modem"},
            },
            {
                "entity_id": "button.doorbell_chime",
                "state": "unknown",
                "attributes": {"friendly_name": "Chuông báo cửa", "area_name": "Sảnh chính"},
            },
            # Internal unsupported Home Assistant entities that must be safely ignored
            {
                "entity_id": "sun.sun",
                "state": "above_horizon",
                "attributes": {"friendly_name": "Sun"},
            },
            {
                "entity_id": "person.owner",
                "state": "home",
                "attributes": {"friendly_name": "Owner"},
            },
        ]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if not self.available:
            return httpx.Response(503, json={"message": "Home Assistant restarting"})
        auth = request.headers.get("Authorization")
        if auth != f"Bearer {self.expected_token}":
            return httpx.Response(401, json={"message": "Unauthorized"})

        path = request.url.path
        if request.method == "GET" and path == "/api/":
            return httpx.Response(200, json={"message": "API running."})

        if request.method == "GET" and path == "/api/states":
            return httpx.Response(200, json=list(self.entities.values()))

        if request.method == "GET" and path.startswith("/api/states/"):
            entity_id = path[len("/api/states/") :]
            entity = self.entities.get(entity_id)
            if entity is None:
                return httpx.Response(404, json={"message": "Entity not found."})
            return httpx.Response(200, json=entity)

        if request.method == "POST" and path == "/api/template":
            if not self.template_areas:
                return httpx.Response(404, json={"message": "Template endpoint disabled"})
            return httpx.Response(200, text=json.dumps(self.template_areas, ensure_ascii=False))

        if path.startswith("/api/config/automation/config/"):
            if self.automation_config_error is not None:
                err_code, err_body = self.automation_config_error
                return httpx.Response(err_code, json=err_body)
            auto_id = path[len("/api/config/automation/config/") :]
            if request.method == "GET":
                cfg = self.automations.get(auto_id)
                if cfg is None:
                    return httpx.Response(404, json={"message": "Resource not found"})
                return httpx.Response(200, json=cfg)
            if request.method == "POST":
                payload = json.loads(request.content.decode("utf-8")) if request.content else {}
                self.register_automation(auto_id, payload, enabled=True)
                return httpx.Response(200, json={"result": "ok"})
            if request.method == "DELETE":
                if auto_id not in self.automations:
                    return httpx.Response(404, json={"message": "Resource not found"})
                self.automations.pop(auto_id, None)
                eid = self._find_automation_entity_id(auto_id)
                if eid is not None:
                    self.entities.pop(eid, None)
                return httpx.Response(200, json={"result": "ok"})

        if path == "/api/config/config_entries/flow":
            if self.config_flows_error is not None:
                err_code, err_body = self.config_flows_error
                return httpx.Response(err_code, json=err_body)
            if request.method == "GET":
                self.flow_requests.append(("GET", path, None))
                return httpx.Response(200, json=list(self.discovered_flows))
            if request.method == "POST":
                payload = json.loads(request.content.decode("utf-8")) if request.content else {}
                self.flow_requests.append(("POST", path, payload))
                handler_name = str(payload.get("handler") or "").strip()
                cb = self.flow_handlers.get(handler_name)
                if cb is None:
                    return httpx.Response(400, json={"message": f"Invalid handler specified: {handler_name}"})
                step = cb("start", None, payload)
                if isinstance(step, httpx.Response):
                    return step
                fid = str(step.get("flow_id") or "")
                if fid and step.get("type") not in {"create_entry", "abort"}:
                    self.active_flows[fid] = dict(step)
                return httpx.Response(200, json=step)

        if path.startswith("/api/config/config_entries/flow/"):
            if self.config_flows_error is not None:
                err_code, err_body = self.config_flows_error
                return httpx.Response(err_code, json=err_body)
            flow_id = path[len("/api/config/config_entries/flow/") :]
            if request.method == "GET":
                self.flow_requests.append(("GET", path, None))
                existing = self.active_flows.get(flow_id)
                if existing is None:
                    return httpx.Response(404, json={"message": "Flow not found"})
                return httpx.Response(200, json=existing)
            if request.method == "POST":
                payload = json.loads(request.content.decode("utf-8")) if request.content else {}
                self.flow_requests.append(("POST", path, payload))
                existing = self.active_flows.get(flow_id)
                if existing is None:
                    return httpx.Response(404, json={"message": "Flow not found"})
                handler_name = str(existing.get("handler") or "")
                cb = self.flow_handlers.get(handler_name)
                if cb is None:
                    return httpx.Response(404, json={"message": "Flow handler missing"})
                step = cb("submit", flow_id, payload)
                if isinstance(step, httpx.Response):
                    return step
                if step.get("type") in {"create_entry", "abort"}:
                    self.active_flows.pop(flow_id, None)
                else:
                    self.active_flows[flow_id] = dict(step)
                return httpx.Response(200, json=step)
            if request.method == "DELETE":
                self.flow_requests.append(("DELETE", path, None))
                if flow_id not in self.active_flows:
                    return httpx.Response(404, json={"message": "Flow not found"})
                self.active_flows.pop(flow_id, None)
                self.cancelled_flow_ids.append(flow_id)
                return httpx.Response(200, json={"result": "ok"})

        if request.method == "POST" and path.startswith("/api/services/"):
            parts = path[len("/api/services/") :].split("/", 1)
            if len(parts) != 2:
                return httpx.Response(400, json={"message": "Invalid service path"})
            domain, service = parts
            payload = json.loads(request.content.decode("utf-8")) if request.content else {}
            self.service_calls.append((domain, service, payload))
            ext_id = str(payload.get("entity_id") or "")
            ent = self.entities.get(ext_id)
            if ent is None:
                return httpx.Response(200, json=[])
            self._apply_service(domain, service, payload, ent)
            return httpx.Response(200, json=[ent])

        return httpx.Response(404, json={"message": "Not found"})

    @staticmethod
    def _apply_service(
        domain: str,
        service: str,
        payload: dict[str, Any],
        ent: dict[str, Any],
    ) -> None:
        if domain in {"light", "switch", "fan", "input_boolean", "climate", "automation"} and service in {
            "turn_on",
            "turn_off",
        }:
            if domain == "climate":
                ent["state"] = "cool" if service == "turn_on" else "off"
            else:
                ent["state"] = "on" if service == "turn_on" else "off"
        elif domain == "climate" and service == "set_temperature":
            temp = payload["temperature"]
            ent["attributes"]["temperature"] = temp
            if ent["state"] == "off":
                ent["state"] = "cool"
        elif domain == "cover":
            if service == "open_cover":
                ent["state"] = "open"
                if "current_position" in ent["attributes"]:
                    ent["attributes"]["current_position"] = 100
            elif service == "close_cover":
                ent["state"] = "closed"
                if "current_position" in ent["attributes"]:
                    ent["attributes"]["current_position"] = 0
            elif service == "set_cover_position":
                pos = int(payload["position"])
                ent["attributes"]["current_position"] = pos
                ent["state"] = "open" if pos > 0 else "closed"
        elif domain in {"scene", "script"} and service == "turn_on":
            ent["state"] = "active"
        elif domain == "button" and service == "press":
            ent["state"] = "2026-12-16T01:30:00Z"
        elif domain == "lock":
            if service == "lock":
                ent["state"] = "locked"
            elif service == "unlock":
                ent["state"] = "unlocked"
        elif domain == "alarm_control_panel":
            if service == "alarm_arm_away":
                ent["state"] = "armed_away"
            elif service == "alarm_disarm":
                ent["state"] = "disarmed"

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def test_ha_bridge_validates_secrets_redacts_tokens_and_discovers_normalized_catalog() -> None:
    assert not hasattr(ha_pkg, "create_home_assistant_bridge")
    ha_server = MockHomeAssistantServer(
        expected_token="ha_llat_secret_998877",
        template_areas={"fan.bedroom_ceiling": " Phòng ngủ "},
    )

    with pytest.raises(ValueError, match="ha_token"):
        HomeAssistantBridge(
            bridge_token="br_ha_secret_112233",
            ha_url="http://ha.local:8123",
            ha_token="   ",
        )

    with pytest.raises(ValueError, match="ha_url"):
        HomeAssistantBridge(
            bridge_token="br_ha_secret_112233",
            ha_url="ftp://ha.local:8123",
            ha_token="ha_llat_secret_998877",
        )

    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        display_name="Home Assistant Gia đình",
        bridge_token="br_ha_secret_112233",
        webhook_secret="wh_ha_secret_445566",
        ha_url="http://ha.local:8123",
        ha_token="ha_llat_secret_998877",
        ha_event_secret="ev_ha_secret_778899",
        alarm_code="9513",
        ha_transport=ha_server.transport(),
    )
    assert isinstance(bridge, HomeAssistantBridge)

    bridge_repr = repr(bridge)
    for secret in (
        "br_ha_secret_112233",
        "wh_ha_secret_445566",
        "ha_llat_secret_998877",
        "ev_ha_secret_778899",
        "9513",
    ):
        assert secret not in bridge_repr

    auth_hdr = {"Authorization": "Bearer br_ha_secret_112233"}

    with TestClient(bridge.app) as client:
        unauth = client.get("/devices")
        assert unauth.status_code == 401
        assert "ha_llat_secret_998877" not in unauth.text
        assert "br_ha_secret_112233" not in unauth.text

        # Lightweight health probe hits ONLY GET /api/ (no /api/states or /api/template scan)
        ha_server.requests.clear()
        health = client.get("/health", headers=auth_hdr)
        assert health.status_code == 200
        health_body = health.json()
        assert health_body["status"] == "ok"
        assert health_body["bridge_id"] == "home_assistant"
        assert health_body["online"] is True
        assert health_body["device_count"] == 0
        assert health_body["supports_schedules"] is True
        assert health_body["supports_onboarding"] is True
        assert len(health_body["discovery_hints"]) >= 10
        assert ha_server.requests == [("GET", "/api/")]

        # When Home Assistant goes down, /health reports 503 offline without leaking ha_token
        ha_server.available = False
        down_health = client.get("/health", headers=auth_hdr)
        assert down_health.status_code == 503
        assert down_health.json()["online"] is False
        assert "ha_llat_secret_998877" not in down_health.text
        ha_server.available = True

        # GET /devices discovers ONLY the 12 entities across the 11 spec domains by default
        cat_resp = client.get("/devices", headers=auth_hdr)
        assert cat_resp.status_code == 200
        for secret in (
            "br_ha_secret_112233",
            "wh_ha_secret_445566",
            "ha_llat_secret_998877",
            "ev_ha_secret_778899",
            "9513",
        ):
            assert secret not in cat_resp.text

        devices = {d["external_id"]: d for d in cat_resp.json()["devices"]}
        for excluded_id in (
            "sun.sun",
            "input_boolean.guest_mode",
            "number.boiler_target",
            "input_number.irrigation_minutes",
            "script.reboot_modem",
            "button.doorbell_chime",
        ):
            assert excluded_id not in devices
        assert len(devices) == 12
        assert devices["person.owner"]["control_type"] == "sensor"
        assert devices["person.owner"]["risk_tier"] == "low"
        assert devices["person.owner"]["state"] == "home"

        # Toggle LOW domains: light, switch, fan (with template area enrichment)
        assert devices["light.living_room"]["control_type"] == "toggle"
        assert devices["light.living_room"]["risk_tier"] == "low"
        assert devices["light.living_room"]["area"] == "Phòng khách"
        assert devices["light.living_room"]["name"] == "Đèn phòng khách"
        assert devices["light.living_room"]["state"] == "off"

        assert devices["switch.coffee_maker"]["control_type"] == "toggle"
        assert devices["switch.coffee_maker"]["risk_tier"] == "low"
        assert devices["switch.coffee_maker"]["area"] == "Phòng bếp"
        assert devices["switch.coffee_maker"]["state"] == "on"

        assert devices["fan.bedroom_ceiling"]["control_type"] == "toggle"
        assert devices["fan.bedroom_ceiling"]["risk_tier"] == "low"
        assert devices["fan.bedroom_ceiling"]["area"] == "Phòng ngủ"

        # Climate -> slider LOW with min/max/step/unit/value
        ac = devices["climate.living_room_ac"]
        assert ac["control_type"] == "slider"
        assert ac["risk_tier"] == "low"
        assert ac["attributes"]["min"] == 16
        assert ac["attributes"]["max"] == 30
        assert ac["attributes"]["step"] == 0.5
        assert ac["attributes"]["unit"] == "°C"
        assert ac["attributes"]["value"] == 25.0

        # Window curtain cover -> slider LOW (0..100 %) vs Garage door cover -> HIGH!
        curtain = devices["cover.living_room_curtain"]
        assert curtain["control_type"] == "slider"
        assert curtain["risk_tier"] == "low"
        assert curtain["attributes"]["min"] == 0
        assert curtain["attributes"]["max"] == 100
        assert curtain["attributes"]["unit"] == "%"
        assert curtain["attributes"]["value"] == 65

        garage = devices["cover.main_garage_door"]
        assert garage["risk_tier"] == "high"
        assert garage["state"] == "closed"

        # Sensors -> read-only sensor LOW
        temp_s = devices["sensor.living_room_temperature"]
        assert temp_s["control_type"] == "sensor"
        assert temp_s["risk_tier"] == "low"
        assert temp_s["state"] == "27.5"
        assert temp_s["attributes"]["unit"] == "°C"

        door_s = devices["binary_sensor.back_door"]
        assert door_s["control_type"] == "sensor"
        assert door_s["risk_tier"] == "low"

        # Scene -> button LOW
        assert devices["scene.movie_night"]["control_type"] == "button"
        assert devices["scene.movie_night"]["risk_tier"] == "low"

        # Lock & Alarm Control Panel -> mandatory HIGH risk_tier with mobile toggle value bools!
        lock = devices["lock.front_door"]
        assert lock["control_type"] == "toggle"
        assert lock["risk_tier"] == "high"
        assert lock["state"] == "locked"
        assert lock["attributes"]["value"] is True
        assert lock["attributes"]["locked"] is True

        alarm = devices["alarm_control_panel.home_security"]
        assert alarm["control_type"] == "toggle"
        assert alarm["risk_tier"] == "high"
        assert alarm["state"] == "disarmed"
        assert alarm["attributes"]["value"] is False
        assert alarm["attributes"]["armed"] is False

        ha_server.requests.clear()
        post_sync_health = client.get("/health", headers=auth_hdr)
        assert post_sync_health.status_code == 200
        assert post_sync_health.json()["device_count"] == 12
        assert ha_server.requests == [("GET", "/api/")]

    # Explicit caller opt-in via include_domains / include_entities enables chosen HA helpers
    optin_bridge = HomeAssistantBridge(
        bridge_id="ha_optin",
        bridge_token="br_ha_optin_112233",
        ha_url="http://ha.local:8123",
        ha_token="ha_llat_secret_998877",
        include_domains=("input_boolean",),
        include_entities=("button.doorbell_chime",),
        ha_transport=ha_server.transport(),
    )
    with TestClient(optin_bridge.app) as optin_client:
        optin_devs = {
            d["external_id"]: d
            for d in optin_client.get(
                "/devices",
                headers={"Authorization": "Bearer br_ha_optin_112233"},
            ).json()["devices"]
        }
        assert "input_boolean.guest_mode" in optin_devs
        assert "button.doorbell_chime" in optin_devs
        assert "script.reboot_modem" not in optin_devs
        r_opt_btn = optin_client.post(
            "/execute",
            headers={"Authorization": "Bearer br_ha_optin_112233"},
            json={"external_id": "button.doorbell_chime", "action": "trigger"},
        )
        assert r_opt_btn.status_code == 200


def test_ha_bridge_translates_bidirectional_service_calls_and_enforces_validation() -> None:
    ha_server = MockHomeAssistantServer(expected_token="ha_llat_exec_secret_555")
    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_exec_secret_111",
        ha_url="http://ha.local:8123",
        ha_token="ha_llat_exec_secret_555",
        alarm_code="8462",
        ha_transport=ha_server.transport(),
    )
    hdr = {"Authorization": "Bearer br_exec_secret_111"}

    with TestClient(bridge.app) as client:
        # Unknown entity, unsupported internal HA domain, and un-opted-in HA helper domains return 404
        for missing_id in ("light.missing_room", "sun.sun", "button.doorbell_chime", "script.reboot_modem"):
            r404 = client.post(
                "/execute",
                headers=hdr,
                json={"external_id": missing_id, "action": "turn_on"},
            )
            assert r404.status_code == 404

        # Read-only sensors and invalid actions/bounds return 400 with zero HA service calls
        for bad_payload in (
            {"external_id": "sensor.living_room_temperature", "action": "turn_on"},
            {"external_id": "binary_sensor.back_door", "action": "turn_off"},
            {"external_id": "light.living_room", "action": "set_value", "value": 50},
            {"external_id": "lock.front_door", "action": "set_value", "value": 1},
            {"external_id": "scene.movie_night", "action": "turn_off"},
            {"external_id": "climate.living_room_ac", "action": "set_value", "value": 10},
            {"external_id": "climate.living_room_ac", "action": "set_value", "value": 40},
            {"external_id": "cover.living_room_curtain", "action": "set_value", "value": 120},
        ):
            r400 = client.post("/execute", headers=hdr, json=bad_payload)
            assert r400.status_code == 400, f"Expected 400 for {bad_payload}, got {r400.status_code}"
        assert ha_server.service_calls == []

        # 1. Toggle domains: light.turn_on & switch.turn_off
        r_light = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "light.living_room", "action": "turn_on"},
        )
        assert r_light.status_code == 200
        assert r_light.json()["device"]["state"] == "on"
        assert r_light.json()["device"]["attributes"]["value"] is True
        assert ha_server.service_calls[-1] == (
            "light",
            "turn_on",
            {"entity_id": "light.living_room"},
        )

        r_sw = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "switch.coffee_maker", "action": "turn_off"},
        )
        assert r_sw.status_code == 200
        assert r_sw.json()["device"]["state"] == "off"
        assert ha_server.service_calls[-1] == (
            "switch",
            "turn_off",
            {"entity_id": "switch.coffee_maker"},
        )

        # 2. Climate: set_value -> climate/set_temperature, turn_off -> climate/turn_off
        r_ac_temp = client.post(
            "/execute",
            headers=hdr,
            json={
                "external_id": "climate.living_room_ac",
                "action": "set_value",
                "value": 23.5,
            },
        )
        assert r_ac_temp.status_code == 200
        assert r_ac_temp.json()["device"]["attributes"]["value"] == 23.5
        assert r_ac_temp.json()["device"]["attributes"]["temperature"] == 23.5
        assert ha_server.service_calls[-1] == (
            "climate",
            "set_temperature",
            {"entity_id": "climate.living_room_ac", "temperature": 23.5},
        )

        r_ac_off = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "climate.living_room_ac", "action": "turn_off"},
        )
        assert r_ac_off.status_code == 200
        assert r_ac_off.json()["device"]["state"] == "off"
        assert ha_server.service_calls[-1] == (
            "climate",
            "turn_off",
            {"entity_id": "climate.living_room_ac"},
        )

        # 3. Cover: curtain set_value/open/close & garage door open/close
        r_curtain_pos = client.post(
            "/execute",
            headers=hdr,
            json={
                "external_id": "cover.living_room_curtain",
                "action": "set_value",
                "value": 30,
            },
        )
        assert r_curtain_pos.status_code == 200
        assert r_curtain_pos.json()["device"]["attributes"]["value"] == 30
        assert ha_server.service_calls[-1] == (
            "cover",
            "set_cover_position",
            {"entity_id": "cover.living_room_curtain", "position": 30},
        )

        r_garage_open = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "cover.main_garage_door", "action": "turn_on"},
        )
        assert r_garage_open.status_code == 200
        assert r_garage_open.json()["device"]["state"] == "open"
        assert ha_server.service_calls[-1] == (
            "cover",
            "open_cover",
            {"entity_id": "cover.main_garage_door"},
        )

        r_garage_close = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "cover.main_garage_door", "action": "turn_off"},
        )
        assert r_garage_close.status_code == 200
        assert r_garage_close.json()["device"]["state"] == "closed"
        assert ha_server.service_calls[-1] == (
            "cover",
            "close_cover",
            {"entity_id": "cover.main_garage_door"},
        )

        # 4. Scene trigger
        r_scene = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "scene.movie_night", "action": "trigger"},
        )
        assert r_scene.status_code == 200
        assert ha_server.service_calls[-1] == (
            "scene",
            "turn_on",
            {"entity_id": "scene.movie_night"},
        )

        # 5. HIGH security domains: lock & alarm_control_panel round-trip mobile toggle cycling
        r_unlock = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "lock.front_door", "action": "turn_off"},
        )
        assert r_unlock.status_code == 200
        assert r_unlock.json()["device"]["state"] == "unlocked"
        assert r_unlock.json()["device"]["attributes"]["value"] is False
        assert r_unlock.json()["device"]["attributes"]["locked"] is False
        assert ha_server.service_calls[-1] == (
            "lock",
            "unlock",
            {"entity_id": "lock.front_door"},
        )

        r_lock = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "lock.front_door", "action": "turn_on"},
        )
        assert r_lock.status_code == 200
        assert r_lock.json()["device"]["state"] == "locked"
        assert r_lock.json()["device"]["attributes"]["value"] is True
        assert r_lock.json()["device"]["attributes"]["locked"] is True
        assert ha_server.service_calls[-1] == (
            "lock",
            "lock",
            {"entity_id": "lock.front_door"},
        )

        r_arm = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "alarm_control_panel.home_security", "action": "turn_on"},
        )
        assert r_arm.status_code == 200
        assert r_arm.json()["device"]["state"] == "armed_away"
        assert r_arm.json()["device"]["attributes"]["value"] is True
        assert r_arm.json()["device"]["attributes"]["armed"] is True
        assert "8462" not in r_arm.text
        assert ha_server.service_calls[-1] == (
            "alarm_control_panel",
            "alarm_arm_away",
            {"entity_id": "alarm_control_panel.home_security", "code": "8462"},
        )

        r_disarm = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "alarm_control_panel.home_security", "action": "turn_off"},
        )
        assert r_disarm.status_code == 200
        assert r_disarm.json()["device"]["state"] == "disarmed"
        assert r_disarm.json()["device"]["attributes"]["value"] is False
        assert r_disarm.json()["device"]["attributes"]["armed"] is False
        assert "8462" not in r_disarm.text
        assert ha_server.service_calls[-1] == (
            "alarm_control_panel",
            "alarm_disarm",
            {"entity_id": "alarm_control_panel.home_security", "code": "8462"},
        )

        # Upstream Home Assistant failure returns 502 without leaking secrets
        ha_server.available = False
        r_down = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "light.living_room", "action": "turn_off"},
        )
        assert r_down.status_code == 502
        assert "ha_llat_exec_secret_555" not in r_down.text
        assert "8462" not in r_down.text


def test_ha_bridge_forwards_automation_events_runs_cli_and_maintains_zero_core_imports() -> None:
    import os
    import subprocess
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path

    ha_server = MockHomeAssistantServer(expected_token="ha_llat_evt_secret_333")
    forwarded_webhooks: list[tuple[str, str | None, dict[str, Any]]] = []

    def _mock_core_webhook(request: httpx.Request) -> httpx.Response:
        wh_hdr = request.headers.get("X-Bridge-Webhook-Secret")
        body = json.loads(request.content.decode("utf-8"))
        forwarded_webhooks.append((request.url.path, wh_hdr, body))
        if wh_hdr != "wh_core_evt_secret_222":
            return httpx.Response(401, json={"detail": "Invalid webhook secret"})
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "alert_id": f"alrt_ha_{len(forwarded_webhooks)}",
                "bridge_id": "home_assistant",
                "device_id": f"home_assistant:{body['device_id']}",
                "severity": body["severity"],
                "recipient_user_ids": ["owner"],
            },
        )

    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_evt_secret_111",
        webhook_secret="wh_core_evt_secret_222",
        ha_url="http://ha.local:8123",
        ha_token="ha_llat_evt_secret_333",
        ha_event_secret="ev_inbound_secret_444",
        core_url="http://aegis-core.local:8000",
        ha_transport=ha_server.transport(),
        core_transport=httpx.MockTransport(_mock_core_webhook),
    )

    with TestClient(bridge.app) as client:
        # Reject unauthenticated or wrong-secret event pushes with 401 and zero secret leaks
        for bad_hdrs in (
            {},
            {"X-HA-Event-Secret": "wrong_secret"},
            {"Authorization": "Bearer wrong_token"},
        ):
            r401 = client.post(
                "/ha/events",
                headers=bad_hdrs,
                json={"entity_id": "binary_sensor.back_door", "state": "on"},
            )
            assert r401.status_code == 401
            for secret in (
                "br_evt_secret_111",
                "wh_core_evt_secret_222",
                "ha_llat_evt_secret_333",
                "ev_inbound_secret_444",
            ):
                assert secret not in r401.text

        # Invalid event payloads return 400
        for bad_body in (
            {},
            {"entity_id": "bad entity id!"},
            {"entity_id": "binary_sensor.back_door", "severity": "apocalyptic"},
        ):
            r400 = client.post(
                "/ha/events",
                headers={"X-HA-Event-Secret": "ev_inbound_secret_444"},
                json=bad_body,
            )
            assert r400.status_code == 400
        assert forwarded_webhooks == []

        # 1. Push HA automation event authenticated via X-HA-Event-Secret (with secret attr scrubbing)
        r_door = client.post(
            "/ha/events",
            headers={"X-HA-Event-Secret": "ev_inbound_secret_444"},
            json={
                "entity_id": "binary_sensor.back_door",
                "friendly_name": "Cảm biến cửa sau",
                "state": "on",
                "severity": "warning",
                "title": "Cửa sau mở ban đêm",
                "message": "Phát hiện cửa sau mở lúc 01:30 sáng.",
                "attributes": {
                    "device_class": "door",
                    "triggered_by": "ha_automation.night_watch",
                    "access_token": "should_be_stripped",
                },
            },
        )
        assert r_door.status_code == 200
        assert r_door.json()["forwarded"]["alert_id"] == "alrt_ha_1"
        assert len(forwarded_webhooks) == 1
        wh_path, wh_secret, wh_payload = forwarded_webhooks[0]
        assert wh_path == "/api/v1/bridges/home_assistant/webhook"
        assert wh_secret == "wh_core_evt_secret_222"
        assert wh_payload["device_id"] == "binary_sensor.back_door"
        assert wh_payload["severity"] == "warning"
        assert wh_payload["title"] == "Cửa sau mở ban đêm"
        assert wh_payload["state"] == "on"
        assert "access_token" not in wh_payload["attributes"]
        assert wh_payload["attributes"]["device_class"] == "door"

        # 2. Push HA alarm triggered event via Bearer bridge_token with automatic severity/title inference
        r_alarm = client.post(
            "/ha/events",
            headers={"Authorization": "Bearer br_evt_secret_111"},
            json={
                "entity_id": "alarm_control_panel.home_security",
                "friendly_name": "Hệ thống báo động trung tâm",
                "state": "triggered",
            },
        )
        assert r_alarm.status_code == 200
        assert len(forwarded_webhooks) == 2
        _, _, alarm_wh = forwarded_webhooks[1]
        assert alarm_wh["device_id"] == "alarm_control_panel.home_security"
        assert alarm_wh["severity"] == "critical"
        assert "Hệ thống báo động trung tâm" in alarm_wh["title"]
        assert alarm_wh["state"] == "triggered"

    # 3. Runnable CLI entrypoint: python -m bridges.home_assistant --print-catalog
    class _MiniHAHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.headers.get("Authorization") != "Bearer cli_ha_llat_secret_777":
                self.send_response(401)
                self.end_headers()
                return
            if self.path == "/api/states":
                payload = json.dumps(
                    [
                        {
                            "entity_id": "light.desk",
                            "state": "on",
                            "attributes": {"friendly_name": "Đèn bàn", "area_name": "Phòng làm việc"},
                        },
                        {
                            "entity_id": "lock.office_door",
                            "state": "locked",
                            "attributes": {"friendly_name": "Khóa phòng làm việc", "area_name": "Phòng làm việc"},
                        },
                    ],
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    repo_root = Path(__file__).resolve().parents[1]
    httpd = HTTPServer(("127.0.0.1", 0), _MiniHAHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(repo_root)
        env["AEGIS_BRIDGE_TOKEN"] = "cli_br_secret_888"
        env["AEGIS_BRIDGE_WEBHOOK_SECRET"] = "cli_wh_secret_999"
        env["HA_BASE_URL"] = f"http://127.0.0.1:{port}"
        env["HA_ACCESS_TOKEN"] = "cli_ha_llat_secret_777"
        proc = subprocess.run(
            [sys.executable, "-m", "bridges.home_assistant", "--print-catalog"],
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=15,
        )
        assert proc.returncode == 0, proc.stderr
        for secret in ("cli_br_secret_888", "cli_wh_secret_999", "cli_ha_llat_secret_777"):
            assert secret not in proc.stdout
            assert secret not in proc.stderr
        cli_data = json.loads(proc.stdout)
        assert cli_data["bridge_id"] == "home_assistant"
        cli_devs = {d["external_id"]: d for d in cli_data["devices"]}
        assert set(cli_devs) == {"light.desk", "lock.office_door"}
        assert cli_devs["light.desk"]["risk_tier"] == "low"
        assert cli_devs["lock.office_door"]["risk_tier"] == "high"
    finally:
        httpd.shutdown()
        httpd.server_close()

    assert len(sorted((repo_root / "bridges" / "home_assistant").rglob("*.py"))) >= 3
    assert_zero_core_imports_in_bridges(repo_root)


def test_end_to_end_multi_bridge_coexistence_ha_and_custom_sdk_with_assistant_core(
    tmp_path: Any,
) -> None:
    import functools
    from pathlib import Path

    from bridges.reference_custom_bridge import ReferenceCustomBridge

    ha_server = MockHomeAssistantServer(expected_token="ha_e2e_llat_secret_9001")
    late_core_tx = LateBoundTransport()

    ha_bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        display_name="Home Assistant Nhà Chính",
        bridge_token="br_e2e_ha_tok_8001",
        webhook_secret="wh_e2e_ha_sec_8002",
        ha_url="http://ha.local:8123",
        ha_token="ha_e2e_llat_secret_9001",
        ha_event_secret="ev_e2e_ha_sec_8003",
        alarm_code="7391",
        base_url="http://ha-bridge.local:9120",
        core_url="http://aegis-core.local",
        ha_transport=ha_server.transport(),
        core_transport=late_core_tx,
    )

    custom_bridge = ReferenceCustomBridge(
        bridge_id="custom_lab",
        display_name="Cầu nối Phần cứng Tự chế Phòng Kỹ thuật",
        bridge_token="br_e2e_custom_tok_7001",
        webhook_secret="wh_e2e_custom_sec_7002",
        base_url="http://custom-lab.local:9110",
        core_url="http://aegis-core.local",
    )

    class _MultiBridgeRouterTransport(httpx.AsyncBaseTransport):
        def __init__(self) -> None:
            self._ha_tx = httpx.ASGITransport(app=ha_bridge.app)
            self._custom_tx = httpx.ASGITransport(app=custom_bridge.app)

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            host = (request.url.host or "").lower()
            if host == "ha-bridge.local":
                return await self._ha_tx.handle_async_request(request)
            if host == "custom-lab.local":
                return await self._custom_tx.handle_async_request(request)
            return httpx.Response(404, json={"detail": f"Unknown bridge host '{host}'"})

    def _mock_ollama(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content.decode("utf-8"))["messages"]
        last = messages[-1]
        last_text = str(last.get("content") or "")

        if last.get("role") == "tool":
            tool_blob = collect_trailing_tool_output(messages)
            reply = (
                "Đã bật đèn phòng khách, chỉnh điều hòa 24°C qua Home Assistant "
                "và bật đèn bàn kỹ thuật tự chế trong cùng một lượt."
                if ("light.living_room" in tool_blob and "workbench_lamp" in tool_blob)
                else "Đã thực hiện yêu cầu điều khiển thiết bị."
            )
            return chat_completion_response(reply, cmpl_id="cmpl-multi-tool")

        if "CHẤP THUẬN" in last_text:
            return chat_completion_response(
                "Đã mở khóa thông minh cửa chính sau khi bạn phê duyệt.",
                cmpl_id="cmpl-multi-appr",
            )

        low_u = last_text.lower()
        if "đồng thời" in low_u:
            tcalls = [
                make_tool_call(
                    "call_ha_light",
                    "control_connected_device",
                    {"device_id": "home_assistant:light.living_room", "action": "turn_on"},
                ),
                make_tool_call(
                    "call_ha_ac",
                    "control_connected_device",
                    {
                        "device_id": "home_assistant:climate.living_room_ac",
                        "action": "set_value",
                        "value": 24,
                    },
                ),
                make_tool_call(
                    "call_custom_lamp",
                    "control_connected_device",
                    {"device_id": "custom_lab:workbench_lamp", "action": "turn_on"},
                ),
            ]
        elif "mở khóa cửa chính" in low_u:
            tcalls = [
                make_tool_call(
                    "call_ha_front_lock",
                    "control_connected_device",
                    {"device_id": "home_assistant:lock.front_door", "action": "turn_off"},
                )
            ]
        elif "quạt hút" in low_u:
            tcalls = [
                make_tool_call(
                    "call_custom_fan_while_ha_down",
                    "control_connected_device",
                    {
                        "device_id": "custom_lab:exhaust_fan_pwm",
                        "action": "set_value",
                        "value": 60,
                    },
                )
            ]
        else:
            tcalls = []
        return tool_calls_response(tcalls, cmpl_id="cmpl-multi-req")

    core_app = build_test_core_app(
        Path(tmp_path),
        bridge_transport=_MultiBridgeRouterTransport(),
        llm_handler=_mock_ollama,
    )
    core_asgi_transport = httpx.ASGITransport(app=core_app)
    late_core_tx.target = core_asgi_transport

    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}
    bob_hdr = {"Authorization": "Bearer tok_bob"}

    with TestClient(core_app) as client, TestClient(ha_bridge.app) as ha_bridge_client:
        assert client.portal is not None

        # 1. Register & sync BOTH Home Assistant Bridge AND Reference Custom Bridge into Assistant Core
        ha_reg = client.portal.call(
            functools.partial(
                ha_bridge.register_with_core,
                owner_token="tok_owner",
                transport=core_asgi_transport,
            )
        )
        custom_reg = client.portal.call(
            functools.partial(
                custom_bridge.register_with_core,
                owner_token="tok_owner",
                transport=core_asgi_transport,
            )
        )
        assert ha_reg["synced_count"] == 12
        assert custom_reg["synced_count"] == 4

        # Verify Owner Console lists both bridges with zero leaked tokens/codes
        bridges_resp = client.get("/api/v1/owner/bridges", headers=owner_hdr)
        assert bridges_resp.status_code == 200
        for secret in (
            "ha_e2e_llat_secret_9001",
            "br_e2e_ha_tok_8001",
            "wh_e2e_ha_sec_8002",
            "ev_e2e_ha_sec_8003",
            "7391",
            "br_e2e_custom_tok_7001",
            "wh_e2e_custom_sec_7002",
        ):
            assert secret not in bridges_resp.text
        assert {b["bridge_id"] for b in bridges_resp.json()["bridges"]} == {
            "home_assistant",
            "custom_lab",
        }

        # 2. Configure Access Policy:
        # - Alice gets 'Phòng khách' (HA), 'Phòng kỹ thuật' (Custom), + HIGH HA front_door & garage
        # - Bob gets ONLY 'Phòng bếp' (HA coffee maker)
        assert (
            client.put(
                "/api/v1/owner/bridges/access-policy/alice",
                headers=owner_hdr,
                json={
                    "areas": ["Phòng khách", "Phòng kỹ thuật"],
                    "device_ids": [
                        "home_assistant:lock.front_door",
                        "home_assistant:cover.main_garage_door",
                    ],
                },
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/v1/owner/bridges/access-policy/bob",
                headers=owner_hdr,
                json={"areas": ["Phòng bếp"]},
            ).status_code
            == 200
        )

        # Bob only sees switch.coffee_maker and gets 403 on HA lock before reaching HA bridge
        bob_devs = client.get("/api/v1/devices/connected", headers=bob_hdr).json()["devices"]
        assert [d["device_id"] for d in bob_devs] == ["home_assistant:switch.coffee_maker"]
        bob_denied = client.post(
            "/api/v1/devices/connected/home_assistant:lock.front_door/action",
            headers=bob_hdr,
            json={"action": "turn_off", "session_id": "bob_lock_attempt"},
        )
        assert bob_denied.status_code == 403
        assert ha_server.entities["lock.front_door"]["state"] == "locked"

        # 3. Same-turn multi-bridge natural-language chat control (Spec User Story 4):
        # Alice controls HA light + HA climate + Custom hardware lamp in ONE chat turn!
        chat_multi = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={
                "message": "Hãy bật đồng thời đèn phòng khách, chỉnh điều hòa 24 độ và bật đèn bàn kỹ thuật.",
                "session_id": "alice_multi_bridge_turn",
            },
        )
        assert chat_multi.status_code == 200
        assert "cùng một lượt" in chat_multi.json()["reply"]
        assert ha_server.entities["light.living_room"]["state"] == "on"
        assert ha_server.entities["climate.living_room_ac"]["attributes"]["temperature"] == 24
        assert custom_bridge.board.lamp_on is True

        # 4. HIGH security HA devices (lock.front_door & cover.main_garage_door) enforce 202 Approval Request
        chat_lock = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={
                "message": "Mở khóa cửa chính cho khách vào giúp tôi.",
                "session_id": "alice_ha_lock_turn",
            },
        )
        assert chat_lock.status_code == 202
        lock_appr_id = chat_lock.json()["approval_request"]["approval_id"]
        assert ha_server.entities["lock.front_door"]["state"] == "locked"

        assert (
            client.post(
                f"/api/v1/approvals/{lock_appr_id}/decide",
                headers=alice_hdr,
                json={"decision": "approve", "reason": "Xác nhận mở cửa chính"},
            ).status_code
            == 200
        )
        assert ha_server.entities["lock.front_door"]["state"] == "unlocked"

        garage_req = client.post(
            "/api/v1/devices/connected/home_assistant:cover.main_garage_door/action",
            headers=alice_hdr,
            json={"action": "turn_on", "session_id": "alice_garage_rest"},
        )
        assert garage_req.status_code == 202
        garage_appr_id = garage_req.json()["approval_request"]["approval_id"]
        assert ha_server.entities["cover.main_garage_door"]["state"] == "closed"

        assert (
            client.post(
                f"/api/v1/approvals/{garage_appr_id}/decide",
                headers=alice_hdr,
                json={"decision": "approve", "reason": "Xác nhận mở cửa gara"},
            ).status_code
            == 200
        )
        assert ha_server.entities["cover.main_garage_door"]["state"] == "open"

        register_test_companion_devices(
            client,
            (
                (alice_hdr, "phone_alice_ha", "Alice Aegis Phone"),
                (bob_hdr, "phone_bob_ha", "Bob Aegis Phone"),
            ),
        )

        with (
            client.websocket_connect(
                "/api/v1/companion/ws?device_id=phone_alice_ha&token=tok_alice"
            ) as ws_alice,
            client.websocket_connect(
                "/api/v1/companion/ws?device_id=phone_bob_ha&token=tok_bob"
            ) as ws_bob,
        ):
            ev_push = ha_bridge_client.post(
                "/ha/events",
                headers={"X-HA-Event-Secret": "ev_e2e_ha_sec_8003"},
                json={
                    "entity_id": "lock.front_door",
                    "friendly_name": "Khóa thông minh cửa chính",
                    "state": "jammed",
                    "severity": "critical",
                    "title": "Cảnh báo kẹt chốt khóa cửa chính",
                    "message": "Kịch bản Home Assistant phát hiện chốt cửa chính bị kẹt.",
                },
            )
            assert ev_push.status_code == 200

            alice_ws_frame = ws_alice.receive_json()
            assert alice_ws_frame["type"] == "bridge.alert.v1"
            assert alice_ws_frame["bridge_id"] == "home_assistant"
            assert alice_ws_frame["device_id"] == "home_assistant:lock.front_door"
            assert alice_ws_frame["severity"] == "critical"

            # Bob has no Access Policy for lock.front_door -> zero alert frames delivered
            ws_bob.send_json({"type": "ping"})
            assert ws_bob.receive_json() == {"type": "pong"}
            assert client.get("/api/v1/devices/alerts", headers=bob_hdr).json()["alerts"] == []

        # 6. Fault-isolation (Spec User Story 5): take Home Assistant Bridge offline;
        # Assistant Core and Reference Custom Bridge continue operating 100% normally!
        ha_bridge.set_online(False)
        ha_health = client.post("/api/v1/owner/bridges/home_assistant/health", headers=owner_hdr)
        assert ha_health.status_code == 200
        assert ha_health.json()["reachable"] is False

        custom_health = client.post("/api/v1/owner/bridges/custom_lab/health", headers=owner_hdr)
        assert custom_health.status_code == 200
        assert custom_health.json()["reachable"] is True

        chat_custom_alive = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={
                "message": "Chỉnh quạt hút phòng kỹ thuật lên 60%.",
                "session_id": "alice_custom_while_ha_offline",
            },
        )
        assert chat_custom_alive.status_code == 200
        assert custom_bridge.board.fan_pwm_percent == 60

        # Trying to actuate an offline HA device fails gracefully with 502 without crashing Core
        ha_act_offline = client.post(
            "/api/v1/devices/connected/home_assistant:light.living_room/action",
            headers=alice_hdr,
            json={"action": "turn_off", "session_id": "alice_ha_offline_attempt"},
        )
        assert ha_act_offline.status_code == 502

        # Entire Ed25519 Receipt audit chain verifies intact across both bridges
        audit_ok = client.get("/api/v1/audit/verify", headers=owner_hdr)
        assert audit_ok.status_code == 200
        assert audit_ok.json()["valid"] is True


def test_ha_bridge_device_schedules_crud_weekly_once_and_control_types() -> None:
    ha_server = MockHomeAssistantServer(expected_token="ha_sched_secret_token_101")
    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_sched_secret_202",
        ha_url="http://ha.local:8123",
        ha_token="ha_sched_secret_token_101",
        include_domains=("number", "input_number", "script", "button"),
        ha_transport=ha_server.transport(),
    )
    hdr = {"Authorization": "Bearer br_sched_secret_202"}

    with TestClient(bridge.app) as client:
        # 1. Health declares supports_schedules=True
        health = client.get("/health", headers=hdr)
        assert health.status_code == 200
        assert health.json()["supports_schedules"] is True

        # 2. Weekly toggle schedule on light.living_room
        r_weekly = client.post(
            "/devices/light.living_room/schedules",
            headers=hdr,
            json={
                "label": "Tắt đèn phòng khách buổi tối",
                "enabled": True,
                "time": "22:30",
                "repeat_mode": "weekly",
                "weekdays": ["fri", "mon", "wed"],
                "action": "turn_off",
            },
        )
        assert r_weekly.status_code == 201, r_weekly.text
        weekly = r_weekly.json()["schedule"]
        weekly_id = weekly["schedule_id"]
        assert weekly_id.startswith("aegis_sched_")
        assert weekly["device_id"] == "home_assistant:light.living_room"
        assert weekly["label"] == "Tắt đèn phòng khách buổi tối"
        assert weekly["enabled"] is True
        assert weekly["time"] == "22:30"
        assert weekly["repeat_mode"] == "weekly"
        assert weekly["weekdays"] == ["mon", "wed", "fri"]
        assert weekly["action"] == "turn_off"

        ha_weekly_cfg = ha_server.automations[weekly_id]
        assert ha_weekly_cfg["id"] == weekly_id
        assert ha_weekly_cfg["trigger"] == [{"platform": "time", "at": "22:30:00"}]
        assert ha_weekly_cfg["condition"] == [
            {"condition": "time", "weekday": ["mon", "wed", "fri"]}
        ]
        assert ha_weekly_cfg["action"] == [
            {"service": "light.turn_off", "target": {"entity_id": "light.living_room"}}
        ]
        desc_meta = json.loads(ha_weekly_cfg["description"])
        assert desc_meta["aegis_schedule_v1"]["external_id"] == "light.living_room"

        # 3. Once slider schedule on climate.living_room_ac appends self-disabling automation.turn_off
        r_once = client.post(
            "/devices/climate.living_room_ac/schedules",
            headers=hdr,
            json={
                "label": "Làm mát trước khi ngủ",
                "enabled": True,
                "time": "21:15",
                "repeat_mode": "once",
                "action": "set_value",
                "value": 24,
            },
        )
        assert r_once.status_code == 201, r_once.text
        once_sched = r_once.json()["schedule"]
        once_id = once_sched["schedule_id"]
        assert once_id.startswith("aegis_sched_")
        assert once_sched["device_id"] == "home_assistant:climate.living_room_ac"
        assert once_sched["repeat_mode"] == "once"
        assert once_sched["weekdays"] == []
        assert once_sched["action"] == "set_value"
        assert once_sched["value"] == 24

        ha_once_cfg = ha_server.automations[once_id]
        assert ha_once_cfg["trigger"] == [{"platform": "time", "at": "21:15:00"}]
        assert ha_once_cfg["condition"] == []
        assert ha_once_cfg["action"] == [
            {
                "service": "climate.set_temperature",
                "target": {"entity_id": "climate.living_room_ac"},
                "data": {"temperature": 24},
            },
            {
                "service": "automation.turn_off",
                "target": {"entity_id": "{{ this.entity_id }}"},
            },
        ]

        # 4. Cover slider, number/input_number sliders, scene/script/button triggers
        r_cover = client.post(
            "/devices/cover.living_room_curtain/schedules",
            headers=hdr,
            json={
                "label": "Mở rèm sáng",
                "time": "06:45",
                "repeat_mode": "weekly",
                "weekdays": ["mon", "tue", "wed", "thu", "fri"],
                "action": "set_value",
                "value": 40,
            },
        )
        assert r_cover.status_code == 201
        cover_id = r_cover.json()["schedule"]["schedule_id"]
        assert ha_server.automations[cover_id]["action"] == [
            {
                "service": "cover.set_cover_position",
                "target": {"entity_id": "cover.living_room_curtain"},
                "data": {"position": 40},
            }
        ]

        r_num = client.post(
            "/devices/number.boiler_target/schedules",
            headers=hdr,
            json={
                "time": "05:30",
                "repeat_mode": "once",
                "action": "set_value",
                "value": 60,
            },
        )
        assert r_num.status_code == 201
        num_id = r_num.json()["schedule"]["schedule_id"]
        assert ha_server.automations[num_id]["action"][0] == {
            "service": "number.set_value",
            "target": {"entity_id": "number.boiler_target"},
            "data": {"value": 60},
        }

        r_in_num = client.post(
            "/devices/input_number.irrigation_minutes/schedules",
            headers=hdr,
            json={
                "time": "06:00",
                "repeat_mode": "once",
                "action": "set_value",
                "value": 25,
            },
        )
        assert r_in_num.status_code == 201
        in_num_id = r_in_num.json()["schedule"]["schedule_id"]
        assert ha_server.automations[in_num_id]["action"][0] == {
            "service": "input_number.set_value",
            "target": {"entity_id": "input_number.irrigation_minutes"},
            "data": {"value": 25},
        }

        r_scene = client.post(
            "/devices/scene.movie_night/schedules",
            headers=hdr,
            json={"time": "20:00", "repeat_mode": "once", "action": "trigger"},
        )
        assert r_scene.status_code == 201
        assert ha_server.automations[r_scene.json()["schedule"]["schedule_id"]]["action"][0] == {
            "service": "scene.turn_on",
            "target": {"entity_id": "scene.movie_night"},
        }

        r_script = client.post(
            "/devices/script.reboot_modem/schedules",
            headers=hdr,
            json={"time": "03:00", "repeat_mode": "weekly", "weekdays": ["sun"], "action": "trigger"},
        )
        assert r_script.status_code == 201
        assert ha_server.automations[r_script.json()["schedule"]["schedule_id"]]["action"] == [
            {"service": "script.turn_on", "target": {"entity_id": "script.reboot_modem"}}
        ]

        r_btn = client.post(
            "/devices/button.doorbell_chime/schedules",
            headers=hdr,
            json={"time": "07:00", "repeat_mode": "once", "action": "trigger"},
        )
        assert r_btn.status_code == 201
        assert ha_server.automations[r_btn.json()["schedule"]["schedule_id"]]["action"][0] == {
            "service": "button.press",
            "target": {"entity_id": "button.doorbell_chime"},
        }

        # 5. Creating with enabled=False disables the newly created HA automation immediately
        r_disabled = client.post(
            "/devices/light.living_room/schedules",
            headers=hdr,
            json={
                "label": "Bật đèn dự phòng",
                "enabled": False,
                "time": "18:00",
                "repeat_mode": "once",
                "action": "turn_on",
            },
        )
        assert r_disabled.status_code == 201
        dis_sched = r_disabled.json()["schedule"]
        assert dis_sched["enabled"] is False
        dis_eid = ha_server._find_automation_entity_id(dis_sched["schedule_id"])
        assert dis_eid is not None
        assert ha_server.entities[dis_eid]["state"] == "off"

    # 6. Stateless reload: a brand new HomeAssistantBridge restores exact per-device schedules from HA
    fresh_bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_sched_secret_202",
        ha_url="http://ha.local:8123",
        ha_token="ha_sched_secret_token_101",
        include_domains=("number", "input_number", "script", "button"),
        ha_transport=ha_server.transport(),
    )
    with TestClient(fresh_bridge.app) as fresh_client:
        list_light = fresh_client.get("/devices/light.living_room/schedules", headers=hdr)
        assert list_light.status_code == 200
        light_items = {s["schedule_id"]: s for s in list_light.json()["schedules"]}
        assert set(light_items) == {weekly_id, dis_sched["schedule_id"]}
        assert light_items[weekly_id]["enabled"] is True
        assert light_items[weekly_id]["weekdays"] == ["mon", "wed", "fri"]
        assert light_items[dis_sched["schedule_id"]]["enabled"] is False

        list_ac = fresh_client.get("/devices/climate.living_room_ac/schedules", headers=hdr)
        assert list_ac.status_code == 200
        assert [s["schedule_id"] for s in list_ac.json()["schedules"]] == [once_id]
        assert list_ac.json()["schedules"][0]["value"] == 24


def test_ha_bridge_device_schedules_patch_delete_and_namespace_isolation() -> None:
    user_auto_cfg = {
        "id": "user_morning_routine_01",
        "alias": "Morning Coffee Routine",
        "description": "User hand-written automation",
        "trigger": [{"platform": "time", "at": "06:30:00"}],
        "condition": [],
        "action": [{"service": "light.turn_on", "target": {"entity_id": "light.living_room"}}],
    }
    numeric_user_auto_cfg = {
        "id": "1700123456789",
        "alias": "HA UI Automation",
        "description": "",
        "trigger": [{"platform": "time", "at": "23:00:00"}],
        "condition": [],
        "action": [{"service": "light.turn_off", "target": {"entity_id": "light.living_room"}}],
    }
    ha_server = MockHomeAssistantServer(
        expected_token="ha_iso_secret_token_303",
        automations={
            "user_morning_routine_01": user_auto_cfg,
            "1700123456789": numeric_user_auto_cfg,
        },
    )
    # Also add a YAML-defined HA automation without any attributes.id
    ha_server.entities["automation.yaml_manual_rule"] = {
        "entity_id": "automation.yaml_manual_rule",
        "state": "on",
        "attributes": {"friendly_name": "YAML Manual Rule"},
    }

    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_iso_secret_404",
        ha_url="http://ha.local:8123",
        ha_token="ha_iso_secret_token_303",
        ha_transport=ha_server.transport(),
    )
    hdr = {"Authorization": "Bearer br_iso_secret_404"}

    with TestClient(bridge.app) as client:
        # 1. Listing schedules ignores ALL user hand-written automations and NEVER queries their configs
        ha_server.requests.clear()
        empty_list = client.get("/devices/light.living_room/schedules", headers=hdr)
        assert empty_list.status_code == 200
        assert empty_list.json()["schedules"] == []
        assert all(
            not path.startswith("/api/config/automation/config/")
            for _, path in ha_server.requests
        )

        # 2. Attempting PATCH or DELETE on user automation IDs returns 404 with ZERO HA API calls
        ha_server.requests.clear()
        for foreign_id in ("user_morning_routine_01", "1700123456789", "yaml_manual_rule"):
            r_patch_foreign = client.patch(
                f"/devices/light.living_room/schedules/{foreign_id}",
                headers=hdr,
                json={"enabled": False},
            )
            assert r_patch_foreign.status_code == 404
            r_del_foreign = client.delete(
                f"/devices/light.living_room/schedules/{foreign_id}",
                headers=hdr,
            )
            assert r_del_foreign.status_code == 404
        assert ha_server.requests == []
        assert "user_morning_routine_01" in ha_server.automations
        assert "1700123456789" in ha_server.automations
        assert ha_server.entities["automation.morning_coffee_routine"]["state"] == "on"
        assert ha_server.entities["automation.yaml_manual_rule"]["state"] == "on"

        # 3. Create an Aegis schedule on light.living_room, then toggle off/on via PATCH
        r_create = client.post(
            "/devices/light.living_room/schedules",
            headers=hdr,
            json={
                "label": "Bật đèn chiều",
                "time": "17:45",
                "repeat_mode": "once",
                "action": "turn_on",
            },
        )
        assert r_create.status_code == 201
        sched_id = r_create.json()["schedule"]["schedule_id"]
        auto_eid = ha_server._find_automation_entity_id(sched_id)
        assert auto_eid is not None

        ha_server.requests.clear()
        r_off = client.patch(
            f"/devices/light.living_room/schedules/{sched_id}",
            headers=hdr,
            json={"enabled": False},
        )
        assert r_off.status_code == 200, r_off.text
        assert r_off.json()["schedule"]["enabled"] is False
        assert ha_server.entities[auto_eid]["state"] == "off"
        assert ha_server.service_calls[-1] == ("automation", "turn_off", {"entity_id": auto_eid})
        # Toggle-only PATCH does not rewrite automations.yaml
        assert all(
            not (method == "POST" and path.startswith("/api/config/automation/config/"))
            for method, path in ha_server.requests
        )

        # 4. Edit time + switch once -> weekly while preserving disabled state (enabled=False)
        r_edit = client.patch(
            f"/devices/light.living_room/schedules/{sched_id}",
            headers=hdr,
            json={
                "label": "Tắt đèn mỗi tối thứ 2-6",
                "time": "22:00",
                "repeat_mode": "weekly",
                "weekdays": ["mon", "tue", "wed", "thu", "fri"],
                "action": "turn_off",
            },
        )
        assert r_edit.status_code == 200, r_edit.text
        edited = r_edit.json()["schedule"]
        assert edited["label"] == "Tắt đèn mỗi tối thứ 2-6"
        assert edited["time"] == "22:00"
        assert edited["repeat_mode"] == "weekly"
        assert edited["weekdays"] == ["mon", "tue", "wed", "thu", "fri"]
        assert edited["action"] == "turn_off"
        assert edited["enabled"] is False
        assert ha_server.entities[auto_eid]["state"] == "off"
        assert ha_server.automations[sched_id]["trigger"] == [{"platform": "time", "at": "22:00:00"}]
        assert ha_server.automations[sched_id]["condition"] == [
            {"condition": "time", "weekday": ["mon", "tue", "wed", "thu", "fri"]}
        ]
        assert ha_server.automations[sched_id]["action"] == [
            {"service": "light.turn_off", "target": {"entity_id": "light.living_room"}}
        ]

        # Re-enable via PATCH
        r_on = client.patch(
            f"/devices/light.living_room/schedules/{sched_id}",
            headers=hdr,
            json={"enabled": True},
        )
        assert r_on.status_code == 200
        assert r_on.json()["schedule"]["enabled"] is True
        assert ha_server.entities[auto_eid]["state"] == "on"

        # 5. Cross-device isolation: switch.coffee_maker cannot PATCH or DELETE light.living_room's schedule
        assert (
            client.patch(
                f"/devices/switch.coffee_maker/schedules/{sched_id}",
                headers=hdr,
                json={"enabled": False},
            ).status_code
            == 404
        )
        assert (
            client.delete(
                f"/devices/switch.coffee_maker/schedules/{sched_id}",
                headers=hdr,
            ).status_code
            == 404
        )
        assert sched_id in ha_server.automations

        # 6. Delete Aegis schedule succeeds, removes only the Aegis automation, and leaves user automations intact
        r_del = client.delete(
            f"/devices/light.living_room/schedules/{sched_id}",
            headers=hdr,
        )
        assert r_del.status_code == 200
        assert r_del.json() == {
            "status": "ok",
            "deleted": True,
            "schedule_id": sched_id,
            "device_id": "home_assistant:light.living_room",
        }
        assert sched_id not in ha_server.automations
        assert client.get("/devices/light.living_room/schedules", headers=hdr).json()["schedules"] == []
        # Deleting again returns 404
        assert (
            client.delete(
                f"/devices/light.living_room/schedules/{sched_id}",
                headers=hdr,
            ).status_code
            == 404
        )
        # User automations are completely untouched
        assert ha_server.automations["user_morning_routine_01"] == user_auto_cfg
        assert ha_server.automations["1700123456789"] == numeric_user_auto_cfg
        assert ha_server.entities["automation.yaml_manual_rule"]["state"] == "on"


def test_ha_bridge_device_schedules_guards_errors_secret_scrubbing_and_core_e2e(
    tmp_path: Any,
) -> None:
    import functools
    from pathlib import Path

    ha_secret = "ha_guard_llat_secret_999"
    br_secret = "br_guard_tok_888"
    alarm_pin = "4242"
    ha_server = MockHomeAssistantServer(expected_token=ha_secret)

    # Pre-seed a legacy Aegis schedule on HIGH-risk lock.front_door to verify inspect/disable/delete
    legacy_lock_id = "aegis_sched_legacy_lock_01"
    ha_server.register_automation(
        legacy_lock_id,
        {
            "id": legacy_lock_id,
            "alias": "Aegis: Khóa cửa cũ",
            "description": json.dumps(
                {
                    "aegis_schedule_v1": {
                        "device_id": "home_assistant:lock.front_door",
                        "external_id": "lock.front_door",
                        "label": "Khóa cửa cũ",
                        "time": "23:00",
                        "repeat_mode": "once",
                        "weekdays": [],
                        "action": "turn_on",
                        "value": None,
                    }
                },
                ensure_ascii=False,
            ),
            "trigger": [{"platform": "time", "at": "23:00:00"}],
            "condition": [],
            "action": [
                {"service": "lock.lock", "target": {"entity_id": "lock.front_door"}},
                {"service": "automation.turn_off", "target": {"entity_id": "{{ this.entity_id }}"}},
            ],
        },
        enabled=True,
    )

    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token=br_secret,
        ha_url="http://ha.local:8123",
        ha_token=ha_secret,
        alarm_code=alarm_pin,
        base_url="http://ha-sched-bridge.local:9120",
        core_url="http://aegis-core.local",
        ha_transport=ha_server.transport(),
    )
    hdr = {"Authorization": f"Bearer {br_secret}"}

    with TestClient(bridge.app) as client:
        # 1. Defense-in-depth: HIGH-risk entities reject create & enable/edit (403)
        for high_eid in ("lock.front_door", "alarm_control_panel.home_security", "cover.main_garage_door"):
            r_high = client.post(
                f"/devices/{high_eid}/schedules",
                headers=hdr,
                json={"time": "22:00", "repeat_mode": "once", "action": "turn_on"},
            )
            assert r_high.status_code == 403, f"Expected 403 for HIGH entity {high_eid}"

        # Legacy HIGH-risk schedule can be listed, disabled, and deleted, but NEVER enabled or edited
        r_lock_list = client.get("/devices/lock.front_door/schedules", headers=hdr)
        assert r_lock_list.status_code == 200
        assert [s["schedule_id"] for s in r_lock_list.json()["schedules"]] == [legacy_lock_id]

        assert (
            client.patch(
                f"/devices/lock.front_door/schedules/{legacy_lock_id}",
                headers=hdr,
                json={"enabled": True},
            ).status_code
            == 403
        )
        assert (
            client.patch(
                f"/devices/lock.front_door/schedules/{legacy_lock_id}",
                headers=hdr,
                json={"time": "23:30"},
            ).status_code
            == 403
        )
        r_lock_dis = client.patch(
            f"/devices/lock.front_door/schedules/{legacy_lock_id}",
            headers=hdr,
            json={"enabled": False},
        )
        assert r_lock_dis.status_code == 200
        assert r_lock_dis.json()["schedule"]["enabled"] is False
        assert (
            client.delete(
                f"/devices/lock.front_door/schedules/{legacy_lock_id}",
                headers=hdr,
            ).status_code
            == 200
        )

        # 2. Read-only sensors, invalid actions, out-of-bounds slider values -> 400; unknown entity -> 404
        for bad_eid, bad_body in (
            ("sensor.living_room_temperature", {"time": "08:00", "repeat_mode": "once", "action": "turn_on"}),
            ("binary_sensor.back_door", {"time": "08:00", "repeat_mode": "once", "action": "turn_off"}),
            ("light.living_room", {"time": "08:00", "repeat_mode": "once", "action": "set_value", "value": 50}),
            ("climate.living_room_ac", {"time": "08:00", "repeat_mode": "once", "action": "set_value", "value": 45}),
            ("cover.living_room_curtain", {"time": "08:00", "repeat_mode": "once", "action": "set_value", "value": 150}),
        ):
            r400 = client.post(f"/devices/{bad_eid}/schedules", headers=hdr, json=bad_body)
            assert r400.status_code == 400, f"Expected 400 for {bad_eid}: {r400.text}"

        for missing_eid in ("light.does_not_exist", "sun.sun"):
            assert client.get(f"/devices/{missing_eid}/schedules", headers=hdr).status_code == 404
            assert (
                client.post(
                    f"/devices/{missing_eid}/schedules",
                    headers=hdr,
                    json={"time": "08:00", "repeat_mode": "once", "action": "turn_on"},
                ).status_code
                == 404
            )

        # 3. HA missing automations.yaml (405/500 echoing secret) -> clear 502 with ZERO secret leaks
        ha_server.automation_config_error = (
            405,
            {"message": f"automations.yaml disabled for token {ha_secret}"},
        )
        r_no_yaml = client.post(
            "/devices/light.living_room/schedules",
            headers=hdr,
            json={"time": "21:00", "repeat_mode": "once", "action": "turn_off"},
        )
        assert r_no_yaml.status_code == 502
        assert "automations.yaml" in r_no_yaml.text.lower()
        for secret in (ha_secret, br_secret, alarm_pin):
            assert secret not in r_no_yaml.text
        ha_server.automation_config_error = None

        # 4. HA down (503) & Bridge offline -> 502 / 503 with ZERO secret leaks
        ha_server.available = False
        r_ha_down = client.get("/devices/light.living_room/schedules", headers=hdr)
        assert r_ha_down.status_code == 502
        for secret in (ha_secret, br_secret, alarm_pin):
            assert secret not in r_ha_down.text
        ha_server.available = True

        bridge.set_online(False)
        r_br_off = client.get("/devices/light.living_room/schedules", headers=hdr)
        assert r_br_off.status_code == 503
        for secret in (ha_secret, br_secret, alarm_pin):
            assert secret not in r_br_off.text
        bridge.set_online(True)

    # 5. End-to-end via Assistant Core gateway: register HA bridge -> supports_schedules=True -> full CRUD + audit
    core_app = build_test_core_app(
        Path(tmp_path),
        bridge_transport=httpx.ASGITransport(app=bridge.app),
    )
    core_tx = httpx.ASGITransport(app=core_app)
    owner_hdr = {"Authorization": "Bearer tok_owner"}

    with TestClient(core_app) as core_client:
        assert core_client.portal is not None
        core_client.portal.call(
            functools.partial(
                bridge.register_with_core,
                owner_token="tok_owner",
                transport=core_tx,
            )
        )
        devs = {
            d["device_id"]: d
            for d in core_client.get("/api/v1/devices/connected", headers=owner_hdr).json()["devices"]
        }
        assert devs["home_assistant:light.living_room"]["supports_schedules"] is True

        c_post = core_client.post(
            "/api/v1/devices/connected/home_assistant:light.living_room/schedules",
            headers=owner_hdr,
            json={
                "label": "Bật đèn đón tối",
                "time": "18:30",
                "repeat_mode": "weekly",
                "weekdays": ["mon", "tue", "wed", "thu", "fri"],
                "action": "turn_on",
            },
        )
        assert c_post.status_code == 201, c_post.text
        c_sid = c_post.json()["schedule"]["schedule_id"]
        assert c_sid.startswith("aegis_sched_")

        c_list = core_client.get(
            "/api/v1/devices/connected/home_assistant:light.living_room/schedules",
            headers=owner_hdr,
        )
        assert c_list.status_code == 200
        assert c_list.json()["supports_schedules"] is True
        assert [s["schedule_id"] for s in c_list.json()["schedules"]] == [c_sid]

        c_patch = core_client.patch(
            f"/api/v1/devices/connected/home_assistant:light.living_room/schedules/{c_sid}",
            headers=owner_hdr,
            json={"enabled": False},
        )
        assert c_patch.status_code == 200
        assert c_patch.json()["schedule"]["enabled"] is False

        c_del = core_client.delete(
            f"/api/v1/devices/connected/home_assistant:light.living_room/schedules/{c_sid}",
            headers=owner_hdr,
        )
        assert c_del.status_code == 200
        assert c_del.json()["deleted"] is True

        audit_ok = core_client.get("/api/v1/audit/verify", headers=owner_hdr)
        assert audit_ok.status_code == 200
        assert audit_ok.json()["valid"] is True


def test_ha_bridge_retries_automation_entity_lookup_during_async_reload() -> None:
    ha_server = MockHomeAssistantServer(expected_token="ha_reload_retry_secret")
    hidden_polls: dict[str, int] = {}

    def _delayed_handler(request: httpx.Request) -> httpx.Response:
        resp = ha_server.handler(request)
        if request.method == "POST" and request.url.path.startswith("/api/config/automation/config/"):
            sid = request.url.path.rsplit("/", 1)[-1]
            hidden_polls[sid] = 3
            return resp
        if request.method == "GET" and request.url.path == "/api/states" and resp.status_code == 200:
            items = resp.json()
            filtered = []
            for item in items:
                attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
                auto_id = attrs.get("id")
                if isinstance(auto_id, str) and hidden_polls.get(auto_id, 0) > 0:
                    hidden_polls[auto_id] -= 1
                    continue
                filtered.append(item)
            return httpx.Response(200, json=filtered)
        return resp

    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_reload_retry_tok",
        ha_url="http://ha.local:8123",
        ha_token="ha_reload_retry_secret",
        ha_transport=httpx.MockTransport(_delayed_handler),
    )
    hdr = {"Authorization": "Bearer br_reload_retry_tok"}

    with TestClient(bridge.app) as client:
        created = client.post(
            "/devices/light.living_room/schedules",
            headers=hdr,
            json={
                "label": "Đèn chờ reload",
                "enabled": False,
                "time": "19:30",
                "repeat_mode": "once",
                "action": "turn_on",
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["schedule"]["schedule_id"]
        assert created.json()["schedule"]["enabled"] is False
        assert hidden_polls[sid] == 0
        auto_eid = ha_server._find_automation_entity_id(sid)
        assert auto_eid is not None
        assert ha_server.entities[auto_eid]["state"] == "off"


def test_ha_bridge_advertises_onboarding_hints_and_lists_discovered_plus_catalog_options() -> None:
    ha_server = MockHomeAssistantServer(
        expected_token="ha_onb_opts_secret",
        discovered_flows=[
            {
                "flow_id": "ha_disc_cast_01",
                "handler": "cast",
                "step_id": "confirm",
                "context": {
                    "source": "zeroconf",
                    "host": "192.168.1.55",
                    "title_placeholders": {"name": "Chromecast Phòng khách"},
                },
            },
            {
                "flow_id": "ha_disc_custom_02",
                "handler": "esphome",
                "step_id": "discovery_confirm",
                "context": {
                    "source": "zeroconf",
                    "host": "192.168.1.77",
                    "title_placeholders": {"name": "ESPHome Đèn bàn"},
                },
            },
            # User-initiated in-progress flow should not be presented as an auto-discovered device
            {
                "flow_id": "ha_user_flow_99",
                "handler": "wled",
                "step_id": "user",
                "context": {"source": "user"},
            },
        ],
    )
    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_onb_opts_tok",
        ha_url="http://ha.local:8123",
        ha_token="ha_onb_opts_secret",
        ha_transport=ha_server.transport(),
    )
    hdr = {"Authorization": "Bearer br_onb_opts_tok"}

    with TestClient(bridge.app) as client:
        health = client.get("/health", headers=hdr)
        assert health.status_code == 200
        h_body = health.json()
        assert h_body["supports_onboarding"] is True

        devs = client.get("/devices", headers=hdr)
        assert devs.status_code == 200
        d_body = devs.json()
        assert d_body["supports_onboarding"] is True
        hints = d_body["discovery_hints"]
        assert hints == h_body["discovery_hints"]

        hints_by_handler = {h["handler"]: h for h in hints}
        assert all(h["transport"] == "wifi" for h in hints)
        assert "_googlecast._tcp" in hints_by_handler["cast"]["mdns_services"]
        assert "_hue._tcp" in hints_by_handler["hue"]["mdns_services"]
        assert "_esphomelib._tcp" in hints_by_handler["esphome"]["mdns_services"]
        assert "_shelly._tcp" in hints_by_handler["shelly"]["mdns_services"]
        assert "shelly" in hints_by_handler["shelly"]["ssdp_terms"]
        assert "_wled._tcp" in hints_by_handler["wled"]["mdns_services"]
        assert "_hap._tcp" in hints_by_handler["homekit_controller"]["mdns_services"]
        assert {"_matter._tcp", "_matterc._tcp"}.issubset(
            set(hints_by_handler["matter"]["mdns_services"])
        )
        assert "yeelight" in hints_by_handler["yeelight"]["ssdp_terms"]
        assert "mediarenderer" in hints_by_handler["dlna_dmr"]["ssdp_terms"]
        assert "internetgatewaydevice" in hints_by_handler["upnp"]["ssdp_terms"]
        assert {"tplink", "kasa", "tapo"}.issubset(
            set(hints_by_handler["tplink"]["ssdp_terms"])
        )

        # GET /onboarding/options merges HA discovered flows at top + curated catalog deduplicated
        opts_resp = client.get("/onboarding/options", headers=hdr)
        assert opts_resp.status_code == 200, opts_resp.text
        options = opts_resp.json()["options"]
        assert len(options) >= 20

        # First two entries are the two HA auto-discovered flows in order
        assert options[0]["discovered"] is True
        assert options[0]["flow_id"] == "ha_disc_cast_01"
        assert options[0]["handler"] == "cast"
        assert options[0]["host"] == "192.168.1.55"
        assert "Chromecast Phòng khách" in options[0]["label"]

        assert options[1]["discovered"] is True
        assert options[1]["flow_id"] == "ha_disc_custom_02"
        assert options[1]["handler"] == "esphome"
        assert options[1]["host"] == "192.168.1.77"
        assert "ESPHome Đèn bàn" in options[1]["label"]

        # Discovered flows and manual catalog are deduplicated separately so manual setup stays searchable
        discovered_opts = [o for o in options if o["discovered"] is True]
        manual_opts = [o for o in options if o["discovered"] is False]
        assert [o["flow_id"] for o in discovered_opts] == ["ha_disc_cast_01", "ha_disc_custom_02"]
        manual_handlers = [o["handler"] for o in manual_opts]
        assert manual_handlers.count("cast") == 1
        assert manual_handlers.count("esphome") == 1
        assert len(manual_handlers) == len(set(manual_handlers))
        handlers_list = [o["handler"] for o in options]
        assert all(o["flow_id"] != "ha_user_flow_99" for o in options)

        expected_catalog = {
            "esphome",
            "hue",
            "cast",
            "shelly",
            "wled",
            "tplink",
            "yeelight",
            "homekit_controller",
            "matter",
            "tuya",
            "xiaomi_miio",
            "smartthings",
            "lg_thinq",
            "mqtt",
            "upnp",
            "dlna_dmr",
            "sonos",
            "broadlink",
            "sensibo",
            "lifx",
        }
        assert expected_catalog.issubset(set(handlers_list))
        assert "ha_onb_opts_secret" not in opts_resp.text

        # Modern HA (2024+) returns 405 on REST GET /api/config/config_entries/flow -> graceful catalog fallback
        ha_server.config_flows_error = (405, {"message": "405: Method Not Allowed"})
        fallback_resp = client.get("/onboarding/options", headers=hdr)
        assert fallback_resp.status_code == 200, fallback_resp.text
        fb_options = fallback_resp.json()["options"]
        assert expected_catalog.issubset({o["handler"] for o in fb_options})
        assert all(o["discovered"] is False for o in fb_options)
        ha_server.config_flows_error = None


def test_ha_bridge_starts_resumes_and_normalizes_all_config_flow_step_and_schema_types() -> None:
    ha_server = MockHomeAssistantServer(expected_token="ha_schema_secret_777")

    # 1. Rich form schema testing every HA data_schema & selector type + discovery prefill
    def _esphome_flow(op: str, flow_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "flow_id": "flow_esphome_01",
            "handler": "esphome",
            "type": "form",
            "step_id": "user",
            "data_schema": [
                {"name": "host", "type": "string", "required": True},
                {
                    "name": "port",
                    "type": "integer",
                    "optional": True,
                    "default": 6053,
                    "valueMin": 1,
                    "valueMax": 65535,
                },
                {"name": "password", "type": "string", "optional": True},
                {"name": "api_key", "type": "string", "required": True},
                {"name": "access_token", "type": "string", "optional": True},
                {"name": "client_secret", "type": "string", "optional": True},
                {"name": "pin", "type": "string", "optional": True},
                {"name": "passcode", "type": "string", "optional": True},
                {
                    "name": "custom_pw",
                    "required": True,
                    "selector": {"text": {"type": "password"}},
                },
                {
                    "name": "gain",
                    "optional": True,
                    "selector": {"number": {"min": 0.5, "max": 10.5, "step": 0.5}},
                },
                {
                    "name": "use_tls",
                    "optional": True,
                    "default": False,
                    "selector": {"boolean": {}},
                },
                {
                    "name": "region",
                    "type": "select",
                    "required": True,
                    "options": [["vn", "Việt Nam"], ["sg", "Singapore"]],
                },
                {
                    "name": "mode",
                    "optional": True,
                    "selector": {
                        "select": {
                            "options": [
                                {"value": "auto", "label": "Tự động"},
                                {"value": "manual", "label": "Thủ công"},
                            ]
                        }
                    },
                },
                {"name": "protocol", "type": "constant", "value": "noise"},
                {
                    "name": "alias",
                    "type": "string",
                    "optional": True,
                    "description": {"suggested_value": "Cảm biến cửa"},
                },
            ],
            "errors": {},
        }

    # 2. Form with empty ip_address & empty port so discovery_data fills both
    def _shelly_flow(op: str, flow_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "flow_id": "flow_shelly_01",
            "handler": "shelly",
            "type": "form",
            "step_id": "user",
            "data_schema": [
                {"name": "ip_address", "type": "string", "required": True},
                {"name": "port", "type": "integer", "optional": True},
            ],
        }

    # 3. Menu step (list[str] format)
    def _hue_menu_list(op: str, flow_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "flow_id": "flow_hue_list",
            "handler": "hue",
            "type": "menu",
            "step_id": "init",
            "menu_options": ["link_bridge", "manual_ip"],
        }

    # 4. Menu step (dict[str, str] format)
    def _mqtt_menu_dict(op: str, flow_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "flow_id": "flow_mqtt_dict",
            "handler": "mqtt",
            "type": "menu",
            "step_id": "broker",
            "menu_options": {
                "local": "Broker MQTT nội bộ",
                "cloud": "Broker MQTT từ xa",
            },
        }

    # 5. External OAuth step
    def _tuya_external(op: str, flow_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "flow_id": "flow_tuya_oauth",
            "handler": "tuya",
            "type": "external",
            "step_id": "auth",
            "url": "https://openapi.tuyaus.com/oauth/authorize?client_id=demo",
        }

    # 6. Abort step
    def _wled_abort(op: str, flow_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "flow_id": "flow_wled_abort",
            "handler": "wled",
            "type": "abort",
            "reason": "already_configured",
        }

    # 7. Immediate create_entry step
    def _cast_create(op: str, flow_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "flow_id": "flow_cast_done",
            "handler": "cast",
            "type": "create_entry",
            "title": "Chromecast Phòng khách",
            "result": {"entry_id": "entry_cast_1", "title": "Chromecast Phòng khách"},
        }

    ha_server.flow_handlers.update(
        {
            "esphome": _esphome_flow,
            "shelly": _shelly_flow,
            "hue": _hue_menu_list,
            "mqtt": _mqtt_menu_dict,
            "tuya": _tuya_external,
            "wled": _wled_abort,
            "cast": _cast_create,
        }
    )
    # Pre-seed an auto-discovered flow in HA that can be resumed via GET /api/config/config_entries/flow/{flow_id}
    ha_server.active_flows["disc_hue_99"] = {
        "flow_id": "disc_hue_99",
        "handler": "hue",
        "type": "form",
        "step_id": "link",
        "data_schema": [],
        "description_placeholders": {"host": "192.168.1.40"},
    }

    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_schema_tok",
        ha_url="http://ha.local:8123",
        ha_token="ha_schema_secret_777",
        ha_transport=ha_server.transport(),
    )
    hdr = {"Authorization": "Bearer br_schema_tok"}

    with TestClient(bridge.app) as client:
        # 1. Start esphome with discovery_data host & port -> fills empty host, keeps HA's explicit port default 6053
        r_esp = client.post(
            "/onboarding/flows",
            headers=hdr,
            json={
                "handler": "esphome",
                "discovery_data": {"host": "192.168.1.88", "port": 9999},
            },
        )
        assert r_esp.status_code == 200, r_esp.text
        step = r_esp.json()["step"]
        assert step["flow_id"] == "flow_esphome_01"
        assert step["handler"] == "esphome"
        assert step["step_type"] == "form"
        assert step["step_id"] == "user"
        assert ha_server.flow_requests[-1] == (
            "POST",
            "/api/config/config_entries/flow",
            {"handler": "esphome", "show_advanced_options": False},
        )

        fields = {f["name"]: f for f in step["fields"]}
        assert fields["host"]["field_type"] == "text"
        assert fields["host"]["required"] is True
        assert fields["host"]["default"] == "192.168.1.88"

        assert fields["port"]["field_type"] == "integer"
        assert fields["port"]["required"] is False
        assert fields["port"]["default"] == 6053
        assert fields["port"]["min_value"] == 1
        assert fields["port"]["max_value"] == 65535

        for secret_field in (
            "password",
            "api_key",
            "access_token",
            "client_secret",
            "pin",
            "passcode",
            "custom_pw",
        ):
            assert fields[secret_field]["field_type"] == "password", secret_field

        assert fields["gain"]["field_type"] == "number"
        assert fields["gain"]["min_value"] == 0.5
        assert fields["gain"]["max_value"] == 10.5

        assert fields["use_tls"]["field_type"] == "boolean"
        assert fields["use_tls"]["default"] is False

        assert fields["region"]["field_type"] == "select"
        assert fields["region"]["options"] == [
            {"value": "vn", "label": "Việt Nam"},
            {"value": "sg", "label": "Singapore"},
        ]

        assert fields["mode"]["field_type"] == "select"
        assert fields["mode"]["options"] == [
            {"value": "auto", "label": "Tự động"},
            {"value": "manual", "label": "Thủ công"},
        ]

        assert fields["protocol"]["field_type"] == "text"
        assert fields["protocol"]["default"] == "noise"

        assert fields["alias"]["default"] == "Cảm biến cửa"
        assert "suggested_value" not in fields["alias"]["description"]

        # 2. Shelly form without defaults gets both ip_address & port pre-filled from candidate
        r_sh = client.post(
            "/onboarding/flows",
            headers=hdr,
            json={
                "handler": "shelly",
                "discovery_data": {"host": "192.168.1.91", "port": 8080},
            },
        )
        assert r_sh.status_code == 200, r_sh.text
        sh_fields = {f["name"]: f for f in r_sh.json()["step"]["fields"]}
        assert sh_fields["ip_address"]["default"] == "192.168.1.91"
        assert sh_fields["port"]["default"] == 8080

        # 3. Resume HA auto-discovered flow by flow_id uses GET /api/config/config_entries/flow/{flow_id}
        r_resume = client.post(
            "/onboarding/flows",
            headers=hdr,
            json={"handler": "hue", "flow_id": "disc_hue_99"},
        )
        assert r_resume.status_code == 200, r_resume.text
        assert ha_server.flow_requests[-1] == ("GET", "/api/config/config_entries/flow/disc_hue_99", None)
        assert r_resume.json()["step"]["flow_id"] == "disc_hue_99"
        assert r_resume.json()["step"]["step_id"] == "link"

        # Resuming non-existent flow_id returns 404
        r_missing = client.post(
            "/onboarding/flows",
            headers=hdr,
            json={"handler": "hue", "flow_id": "nonexistent_flow_404"},
        )
        assert r_missing.status_code == 404

        # 4. Menu (list[str] and dict[str, str])
        r_menu_list = client.post("/onboarding/flows", headers=hdr, json={"handler": "hue"})
        assert r_menu_list.status_code == 200
        ml_step = r_menu_list.json()["step"]
        assert ml_step["step_type"] == "menu"
        assert [m["id"] for m in ml_step["menu_options"]] == ["link_bridge", "manual_ip"]

        r_menu_dict = client.post("/onboarding/flows", headers=hdr, json={"handler": "mqtt"})
        assert r_menu_dict.status_code == 200
        md_step = r_menu_dict.json()["step"]
        assert md_step["step_type"] == "menu"
        assert md_step["menu_options"] == [
            {"id": "local", "label": "Broker MQTT nội bộ", "description": ""},
            {"id": "cloud", "label": "Broker MQTT từ xa", "description": ""},
        ]

        # 5. External OAuth step returns external_url + Vietnamese browser guidance
        r_ext = client.post("/onboarding/flows", headers=hdr, json={"handler": "tuya"})
        assert r_ext.status_code == 200
        ext_step = r_ext.json()["step"]
        assert ext_step["step_type"] == "external"
        assert ext_step["external_url"] == "https://openapi.tuyaus.com/oauth/authorize?client_id=demo"
        assert "trình duyệt" in ext_step["description"].lower()
        assert "Home Assistant" in ext_step["description"]

        # 6. Abort step
        r_abort = client.post("/onboarding/flows", headers=hdr, json={"handler": "wled"})
        assert r_abort.status_code == 200
        ab_step = r_abort.json()["step"]
        assert ab_step["step_type"] == "abort"
        assert ab_step["reason"] == "already_configured"
        assert ab_step["description"]

        # 7. Create entry step
        r_done = client.post("/onboarding/flows", headers=hdr, json={"handler": "cast"})
        assert r_done.status_code == 200
        dn_step = r_done.json()["step"]
        assert dn_step["step_type"] == "create_entry"
        assert dn_step["entry_title"] == "Chromecast Phòng khách"

        # 8. Unknown handler returns 400 without leaking HA token
        r_bad = client.post("/onboarding/flows", headers=hdr, json={"handler": "unknown_integration_xyz"})
        assert r_bad.status_code == 400
        assert "ha_schema_secret_777" not in r_bad.text


def test_ha_bridge_submits_multistep_flow_handles_errors_cancels_and_syncs_new_entity_to_core(
    tmp_path: Any,
) -> None:
    ha_server = MockHomeAssistantServer(expected_token="ha_multi_secret_321")
    stages: dict[str, str] = {}

    def _wled_multistep(op: str, flow_id: str | None, payload: dict[str, Any]) -> Any:
        if op == "start":
            fid = "flow_wled_multi"
            stages[fid] = "menu"
            return {
                "flow_id": fid,
                "handler": "wled",
                "type": "menu",
                "step_id": "init",
                "menu_options": {"manual": "Nhập địa chỉ IP WLED", "auto": "Tự tìm"},
            }
        assert flow_id is not None
        stage = stages.get(flow_id)
        if stage == "menu":
            if payload.get("next_step_id") != "manual":
                return httpx.Response(400, json={"message": "Unsupported menu step"})
            stages[flow_id] = "form"
            return {
                "flow_id": flow_id,
                "handler": "wled",
                "type": "form",
                "step_id": "manual",
                "data_schema": [
                    {"name": "host", "type": "string", "required": True},
                    {"name": "password", "type": "string", "optional": True},
                ],
                "errors": {},
            }
        if stage == "form":
            if payload.get("host") == "192.168.1.1":
                return {
                    "flow_id": flow_id,
                    "handler": "wled",
                    "type": "form",
                    "step_id": "manual",
                    "data_schema": [
                        {"name": "host", "type": "string", "required": True},
                        {"name": "password", "type": "string", "optional": True},
                    ],
                    "errors": {"host": "cannot_connect", "base": "invalid_auth"},
                }
            if payload.get("host") == "bad_schema":
                return httpx.Response(400, json={"message": "Schema validation failed"})
            # Add brand new WLED light entity into Home Assistant on completion
            ha_server.entities["light.wled_desk_strip"] = {
                "entity_id": "light.wled_desk_strip",
                "state": "off",
                "attributes": {
                    "friendly_name": "Dải LED bàn làm việc",
                    "area_name": "Phòng làm việc",
                },
            }
            stages.pop(flow_id, None)
            return {
                "flow_id": flow_id,
                "handler": "wled",
                "type": "create_entry",
                "title": "WLED Desk Strip",
                "result": {"entry_id": "entry_wled_01", "title": "WLED Desk Strip"},
            }
        return httpx.Response(404, json={"message": "Flow not found"})

    def _cancelable_flow(op: str, flow_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "flow_id": "flow_cancel_me",
            "handler": "esphome",
            "type": "form",
            "step_id": "user",
            "data_schema": [{"name": "host", "type": "string", "required": True}],
        }

    ha_server.flow_handlers["wled"] = _wled_multistep
    ha_server.flow_handlers["esphome"] = _cancelable_flow

    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_multi_tok",
        ha_url="http://ha.local:8123",
        ha_token="ha_multi_secret_321",
        ha_transport=ha_server.transport(),
    )
    hdr = {"Authorization": "Bearer br_multi_tok"}

    # Part A: Direct bridge HTTP seam (menu -> form error -> bad 400 -> create_entry + cancel + 404)
    with TestClient(bridge.app) as client:
        s0 = client.post("/onboarding/flows", headers=hdr, json={"handler": "wled"})
        assert s0.status_code == 200, s0.text
        fid = s0.json()["step"]["flow_id"]
        assert s0.json()["step"]["step_type"] == "menu"

        # Submit menu choice via next_step_id
        s1 = client.post(
            f"/onboarding/flows/{fid}",
            headers=hdr,
            json={"next_step_id": "manual"},
        )
        assert s1.status_code == 200, s1.text
        assert ha_server.flow_requests[-1] == (
            "POST",
            f"/api/config/config_entries/flow/{fid}",
            {"next_step_id": "manual"},
        )
        assert s1.json()["step"]["step_type"] == "form"

        # Validation errors returned cleanly on form step
        s_err = client.post(
            f"/onboarding/flows/{fid}",
            headers=hdr,
            json={"user_input": {"host": "192.168.1.1", "password": "wrong_pw_value"}},
        )
        assert s_err.status_code == 200, s_err.text
        assert s_err.json()["step"]["step_type"] == "form"
        assert s_err.json()["step"]["errors"] == {"host": "cannot_connect", "base": "invalid_auth"}

        # HA 400 schema rejection maps to 400 without leaking secrets
        s_400 = client.post(
            f"/onboarding/flows/{fid}",
            headers=hdr,
            json={"user_input": {"host": "bad_schema"}},
        )
        assert s_400.status_code == 400
        assert "ha_multi_secret_321" not in s_400.text

        # Submit missing flow_id -> 404
        s_404 = client.post(
            "/onboarding/flows/missing_flow_xyz",
            headers=hdr,
            json={"user_input": {"host": "192.168.1.120"}},
        )
        assert s_404.status_code == 404

        # Cancel an in-progress flow cleanly, and 404 on second cancel
        c_start = client.post("/onboarding/flows", headers=hdr, json={"handler": "esphome"})
        assert c_start.status_code == 200
        cfid = c_start.json()["step"]["flow_id"]

        c_del = client.delete(f"/onboarding/flows/{cfid}", headers=hdr)
        assert c_del.status_code == 200, c_del.text
        assert c_del.json() == {"status": "ok", "cancelled": True, "flow_id": cfid}
        assert cfid in ha_server.cancelled_flow_ids

        c_del_again = client.delete(f"/onboarding/flows/{cfid}", headers=hdr)
        assert c_del_again.status_code == 404

        # Cancel the first wled flow so Part B can drive the full flow end-to-end through Core
        assert client.delete(f"/onboarding/flows/{fid}", headers=hdr).status_code == 200

    # Part B: End-to-end through Assistant Core gateway (register_with_core -> match -> start -> submit -> immediate entity sync)
    import functools
    from pathlib import Path

    bridge_with_core = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_multi_tok",
        ha_url="http://ha.local:8123",
        ha_token="ha_multi_secret_321",
        base_url="http://ha-bridge.local:9120",
        core_url="http://aegis-core.local",
        ha_transport=ha_server.transport(),
    )
    core_app = build_test_core_app(
        Path(tmp_path),
        bridge_transport=httpx.ASGITransport(app=bridge_with_core.app),
    )
    core_tx = httpx.ASGITransport(app=core_app)
    owner_hdr = {"Authorization": "Bearer tok_owner"}

    with TestClient(core_app) as core_client:
        assert core_client.portal is not None
        core_client.portal.call(
            functools.partial(
                bridge_with_core.register_with_core,
                owner_token="tok_owner",
                transport=core_tx,
            )
        )

        # Wi-Fi candidate match routes _wled._tcp to home_assistant/wled automatically
        match_resp = core_client.post(
            "/api/v1/devices/onboarding/match",
            headers=owner_hdr,
            json={
                "candidates": [
                    {
                        "candidate_id": "wifi_wled_1",
                        "transport": "wifi",
                        "name": "WLED Desk",
                        "host": "192.168.1.120",
                        "mdns_service": "_wled._tcp",
                    }
                ]
            },
        )
        assert match_resp.status_code == 200, match_resp.text
        m_res = match_resp.json()["results"][0]
        assert m_res["matched"] is True
        assert m_res["bridge_id"] == "home_assistant"
        assert m_res["handler"] == "wled"

        # Start flow via Core -> select menu -> submit valid IP -> create_entry triggers immediate Core sync!
        core_start = core_client.post(
            "/api/v1/devices/onboarding/bridges/home_assistant/flows",
            headers=owner_hdr,
            json={"handler": "wled", "discovery_data": {"host": "192.168.1.120"}},
        )
        assert core_start.status_code == 200, core_start.text
        core_fid = core_start.json()["step"]["flow_id"]

        core_menu = core_client.post(
            f"/api/v1/devices/onboarding/bridges/home_assistant/flows/{core_fid}",
            headers=owner_hdr,
            json={"next_step_id": "manual"},
        )
        assert core_menu.status_code == 200, core_menu.text
        assert core_menu.json()["step"]["step_type"] == "form"

        core_done = core_client.post(
            f"/api/v1/devices/onboarding/bridges/home_assistant/flows/{core_fid}",
            headers=owner_hdr,
            json={"user_input": {"host": "192.168.1.120"}},
        )
        assert core_done.status_code == 200, core_done.text
        done_body = core_done.json()
        assert done_body["step"]["step_type"] == "create_entry"
        assert done_body["step"]["entry_title"] == "WLED Desk Strip"
        synced_ids = {d["device_id"] for d in done_body.get("synced_devices") or []}
        assert "home_assistant:light.wled_desk_strip" in synced_ids

        # Newly onboarded entity is immediately visible in Assistant Core connected device list
        listed = core_client.get("/api/v1/devices/connected", headers=owner_hdr)
        assert listed.status_code == 200
        listed_ids = {d["device_id"] for d in listed.json()["devices"]}
        assert "home_assistant:light.wled_desk_strip" in listed_ids


def test_ha_bridge_prefills_name_preserves_discovery_across_menu_and_maps_integer_number_selector() -> None:
    ha_server = MockHomeAssistantServer(expected_token="ha_edge_secret_555")
    stages: dict[str, str] = {}

    def _shelly_menu_then_form(op: str, flow_id: str | None, payload: dict[str, Any]) -> Any:
        if op == "start":
            fid = "flow_shelly_menu_01"
            stages[fid] = "menu"
            return {
                "flow_id": fid,
                "handler": "shelly",
                "type": "menu",
                "step_id": "choose",
                "menu_options": ["manual"],
            }
        assert flow_id is not None
        if stages.get(flow_id) == "menu":
            stages[flow_id] = "form"
            return {
                "flow_id": flow_id,
                "handler": "shelly",
                "type": "form",
                "step_id": "manual",
                "data_schema": [
                    {"name": "host", "type": "string", "required": True},
                    {"name": "port", "type": "integer", "optional": True},
                    {"name": "name", "type": "string", "optional": True},
                    {"name": "device_name", "type": "string", "optional": True},
                    {
                        "name": "poll_interval",
                        "optional": True,
                        "selector": {"number": {"min": 1, "max": 60, "step": 1}},
                    },
                    {
                        "name": "retry_count",
                        "optional": True,
                        "selector": {"number": {"min": 0, "max": 10, "step": 2.0}},
                    },
                    {
                        "name": "sensitivity",
                        "optional": True,
                        "selector": {"number": {"min": 0.0, "max": 1.0, "step": 0.1}},
                    },
                ],
                "errors": {},
            }
        stages.pop(flow_id, None)
        return {
            "flow_id": flow_id,
            "handler": "shelly",
            "type": "create_entry",
            "title": payload.get("name") or "Shelly Plug",
            "result": {"entry_id": "entry_sh_1", "title": payload.get("name") or "Shelly Plug"},
        }

    ha_server.flow_handlers["shelly"] = _shelly_menu_then_form
    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_edge_tok",
        ha_url="http://ha.local:8123",
        ha_token="ha_edge_secret_555",
        ha_transport=ha_server.transport(),
    )
    hdr = {"Authorization": "Bearer br_edge_tok"}

    with TestClient(bridge.app) as client:
        # Reject path traversal in flow_id at the bridge boundary
        r_trav = client.post(
            "/onboarding/flows",
            headers=hdr,
            json={"handler": "shelly", "flow_id": "..secret"},
        )
        assert r_trav.status_code == 400

        # Step 1 (menu) retains discovery_data keyed by flow_id
        s1 = client.post(
            "/onboarding/flows",
            headers=hdr,
            json={
                "handler": "shelly",
                "discovery_data": {
                    "host": "192.168.1.64",
                    "port": 8081,
                    "name": "Ổ cắm Phòng khách",
                },
            },
        )
        assert s1.status_code == 200, s1.text
        fid = s1.json()["step"]["flow_id"]
        assert s1.json()["step"]["step_type"] == "menu"
        assert fid in bridge._flow_discovery_data

        # Step 2 (form) receives prefilled host, port, name, device_name + integer number selectors
        s2 = client.post(
            f"/onboarding/flows/{fid}",
            headers=hdr,
            json={"next_step_id": "manual"},
        )
        assert s2.status_code == 200, s2.text
        fields = {f["name"]: f for f in s2.json()["step"]["fields"]}
        assert fields["host"]["default"] == "192.168.1.64"
        assert fields["port"]["default"] == 8081
        assert fields["name"]["default"] == "Ổ cắm Phòng khách"
        assert fields["device_name"]["default"] == "Ổ cắm Phòng khách"
        assert fields["poll_interval"]["field_type"] == "integer"
        assert fields["retry_count"]["field_type"] == "integer"
        assert fields["sensitivity"]["field_type"] == "number"

        # Terminal create_entry clears retained discovery_data
        s3 = client.post(
            f"/onboarding/flows/{fid}",
            headers=hdr,
            json={"user_input": {"host": "192.168.1.64", "name": "Ổ cắm Phòng khách"}},
        )
        assert s3.status_code == 200, s3.text
        assert s3.json()["step"]["step_type"] == "create_entry"
        assert fid not in bridge._flow_discovery_data


def test_ha_bridge_filters_builtin_system_and_diagnostic_sensors_unless_explicitly_included():
    ha_server = MockHomeAssistantServer(
        entities=[
            {
                "entity_id": "sensor.backup_backup_manager_state",
                "state": "idle",
                "attributes": {"friendly_name": "Backup Manager State"},
            },
            {
                "entity_id": "sensor.sun_next_dawn",
                "state": "2026-12-17T07:03:48+00:00",
                "attributes": {"friendly_name": "Sun Next Dawn", "device_class": "timestamp"},
            },
            {
                "entity_id": "sensor.sun_next_rising",
                "state": "2026-12-17T07:46:00+00:00",
                "attributes": {"friendly_name": "Sun Next Rising", "device_class": "timestamp"},
            },
            {
                "entity_id": "binary_sensor.remote_ui",
                "state": "off",
                "attributes": {"friendly_name": "Remote UI"},
            },
            {
                "entity_id": "sensor.router_uptime",
                "state": "12345",
                "attributes": {"friendly_name": "Router Uptime", "entity_category": "diagnostic"},
            },
            {
                "entity_id": "sensor.living_room_temperature",
                "state": "24.5",
                "attributes": {
                    "friendly_name": "Nhiệt độ phòng khách",
                    "device_class": "temperature",
                    "unit_of_measurement": "°C",
                },
            },
        ]
    )
    hdr = {"Authorization": "Bearer br_filter_tok"}

    bridge_default = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_filter_tok",
        ha_url="http://ha.local:8123",
        ha_token="ha_llat_super_secret_token_2026",
        ha_transport=ha_server.transport(),
    )
    with TestClient(bridge_default.app) as client:
        resp = client.get("/devices", headers=hdr)
        assert resp.status_code == 200, resp.text
        ids = {d["external_id"] for d in resp.json()["devices"]}
        assert ids == {"sensor.living_room_temperature"}

    bridge_override = HomeAssistantBridge(
        bridge_id="home_assistant",
        bridge_token="br_filter_tok",
        ha_url="http://ha.local:8123",
        ha_token="ha_llat_super_secret_token_2026",
        ha_transport=ha_server.transport(),
        include_entities={"sensor.sun_next_rising", "sensor.router_uptime"},
    )
    with TestClient(bridge_override.app) as client:
        resp = client.get("/devices", headers=hdr)
        assert resp.status_code == 200, resp.text
        ids = {d["external_id"] for d in resp.json()["devices"]}
        assert ids == {
            "sensor.living_room_temperature",
            "sensor.sun_next_rising",
            "sensor.router_uptime",
        }













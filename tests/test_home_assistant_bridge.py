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
    """In-process stateful mock of Home Assistant's REST API (/api/, /api/states, /api/services)."""

    def __init__(
        self,
        *,
        expected_token: str = "ha_llat_super_secret_token_2026",
        entities: list[dict[str, Any]] | None = None,
        template_areas: dict[str, str] | None = None,
    ) -> None:
        self.expected_token = expected_token
        self.available = True
        self.entities: dict[str, dict[str, Any]] = {
            item["entity_id"]: {
                "entity_id": item["entity_id"],
                "state": item["state"],
                "attributes": dict(item.get("attributes") or {}),
            }
            for item in (entities or self.default_entities())
        }
        self.template_areas = dict(template_areas or {})
        self.service_calls: list[tuple[str, str, dict[str, Any]]] = []
        self.requests: list[tuple[str, str]] = []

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
        if domain in {"light", "switch", "fan", "input_boolean", "climate"} and service in {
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
        assert health.json() == {
            "status": "ok",
            "bridge_id": "home_assistant",
            "online": True,
            "device_count": 0,
            "supports_schedules": False,
        }
        assert ha_server.requests == [("GET", "/api/")]

        # When Home Assistant goes down, /health reports 503 offline without leaking ha_token
        ha_server.available = False
        down_health = client.get("/health", headers=auth_hdr)
        assert down_health.status_code == 503
        assert down_health.json()["online"] is False
        assert "ha_llat_secret_998877" not in down_health.text
        ha_server.available = True

        # GET /devices discovers ONLY the 11 entities across the 10 spec domains by default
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
            "person.owner",
            "input_boolean.guest_mode",
            "number.boiler_target",
            "input_number.irrigation_minutes",
            "script.reboot_modem",
            "button.doorbell_chime",
        ):
            assert excluded_id not in devices
        assert len(devices) == 11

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
        assert post_sync_health.json()["device_count"] == 11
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
        assert ha_reg["synced_count"] == 11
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




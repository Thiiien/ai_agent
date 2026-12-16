from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import bridges.sdk as bridge_sdk
from bridges.sdk import (
    AegisDeviceBridge,
    BridgeActionError,
    ConnectedDeviceAction,
    DeviceDefinition,
    DeviceNotFoundError,
    DeviceState,
    ExecuteCommand,
)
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


def test_sdk_validates_device_schemas_redacts_secrets_and_authenticates_health_and_catalog() -> None:
    assert ConnectedDeviceAction is not None
    assert not hasattr(bridge_sdk, "DeviceAction")
    with pytest.raises(ValueError, match="bridge_token"):
        AegisDeviceBridge(bridge_id="lab_node", bridge_token="   ")

    with pytest.raises(ValueError, match="bridge_id"):
        AegisDeviceBridge(bridge_id="bad bridge/id!", bridge_token="tok_valid_123")

    bridge = AegisDeviceBridge(
        bridge_id="lab_node",
        display_name="Lab Hardware Bridge",
        bridge_token="br_tok_ultra_secret_901",
        webhook_secret="wh_sec_ultra_secret_902",
        base_url="http://lab-node.local:9100",
    )
    assert "br_tok_ultra_secret_901" not in repr(bridge)
    assert "wh_sec_ultra_secret_902" not in repr(bridge)

    with pytest.raises(ValueError, match="external_id"):
        DeviceDefinition(
            external_id="bad/id with spaces",
            name="Bad ID",
            control_type="toggle",
            risk_tier="low",
        )

    with pytest.raises(ValueError, match="control_type"):
        DeviceDefinition(
            external_id="bad_ctrl",
            name="Bad Control",
            control_type="thermostat",  # type: ignore[arg-type]
            risk_tier="low",
        )

    with pytest.raises(ValueError, match="risk_tier"):
        DeviceDefinition(
            external_id="bad_tier",
            name="Bad Tier",
            control_type="toggle",
            risk_tier="extreme",  # type: ignore[arg-type]
        )

    with pytest.raises(ValueError, match="slider"):
        DeviceDefinition(
            external_id="bad_slider_missing_bounds",
            name="Missing Slider Bounds",
            control_type="slider",
            risk_tier="low",
        )

    with pytest.raises(ValueError, match="min"):
        DeviceDefinition(
            external_id="bad_slider_inverted",
            name="Inverted Slider",
            control_type="slider",
            risk_tier="low",
            attributes={"min": 100, "max": 20},
        )

    with pytest.raises(ValueError, match="sensor"):
        bridge.add_device(
            DeviceDefinition(
                external_id="ro_temp",
                name="Read Only Temp",
                control_type="sensor",
                risk_tier="low",
            ),
            execute=lambda _action, _val: DeviceState(state="25"),
        )

    @bridge.device(
        external_id="air_sensor",
        name="Cảm biến không khí",
        area="Phòng Lab",
        control_type="sensor",
        risk_tier="LOW",
    )
    def _read_air() -> DeviceState:
        return DeviceState(state="418", attributes={"value": 418, "unit": "ppm"})

    @bridge.device(
        external_id="bench_lamp",
        name="Đèn bàn",
        area="Phòng Lab",
        control_type="toggle",
        risk_tier="low",
        state="off",
        attributes={"value": False},
    )
    def _exec_lamp(action: str, _value: object) -> DeviceState:
        on = action == "turn_on"
        return DeviceState(state="on" if on else "off", attributes={"value": on})

    @bridge.device(
        external_id="fan_speed",
        name="Quạt hút",
        area="Phòng Lab",
        control_type="slider",
        risk_tier="MEDIUM",
        state="30",
        min_value=0,
        max_value=100,
        step=1,
        unit="%",
    )
    def _exec_fan(_action: str, value: object) -> DeviceState:
        pct = int(value)  # type: ignore[arg-type]
        return DeviceState(
            state=str(pct),
            attributes={"value": pct, "min": 0, "max": 100, "step": 1, "unit": "%"},
        )

    @bridge.device(
        external_id=" emergency_buzzer ".strip(),
        name="Còi báo hiệu",
        area="Khu an ninh",
        control_type="button",
        risk_tier="HIGH",
        state="idle",
    )
    def _exec_buzzer(_action: str, _value: object) -> DeviceState:
        return DeviceState(state="triggered", attributes={"pulsed": True})

    with pytest.raises(ValueError, match="already registered"):
        bridge.add_device(
            DeviceDefinition(
                external_id="bench_lamp",
                name="Duplicate Lamp",
                control_type="toggle",
                risk_tier="low",
            )
        )

    auth_hdr = {"Authorization": "Bearer br_tok_ultra_secret_901"}

    with TestClient(bridge.app) as client:
        # Missing, wrong, or non-ASCII Bearer tokens return 401 and never leak secrets
        for bad_headers in (
            {},
            {"Authorization": "Basic dXNlcjpwYXNz"},
            {"Authorization": "Bearer wrong_token"},
            {"Authorization": b"Bearer \xc3\xbc\xc3\xb1-non-ascii"},
        ):
            for method, path in (("GET", "/health"), ("GET", "/devices"), ("POST", "/execute")):
                resp = client.request(
                    method,
                    path,
                    headers=bad_headers,
                    json={"external_id": "bench_lamp", "action": "turn_on"}
                    if method == "POST"
                    else None,
                )
                assert resp.status_code == 401
                assert "br_tok_ultra_secret_901" not in resp.text
                assert "wh_sec_ultra_secret_902" not in resp.text

        health = client.get("/health", headers=auth_hdr)
        assert health.status_code == 200
        assert health.json() == {
            "status": "ok",
            "bridge_id": "lab_node",
            "online": True,
            "device_count": 4,
            "supports_schedules": False,
            "supports_onboarding": False,
            "discovery_hints": [],
        }
        assert "br_tok_ultra_secret_901" not in health.text
        assert "wh_sec_ultra_secret_902" not in health.text

        # Hardware link offline state surfaces 503 across /health, /devices, and /execute
        bridge.set_online(False)
        offline_health = client.get("/health", headers=auth_hdr)
        assert offline_health.status_code == 503
        assert offline_health.json()["online"] is False
        assert client.get("/devices", headers=auth_hdr).status_code == 503
        assert (
            client.post(
                "/execute",
                headers=auth_hdr,
                json={"external_id": "bench_lamp", "action": "turn_on"},
            ).status_code
            == 503
        )
        bridge.set_online(True)

        catalog_resp = client.get("/devices", headers=auth_hdr)
        assert catalog_resp.status_code == 200
        assert "br_tok_ultra_secret_901" not in catalog_resp.text
        devices = {d["external_id"]: d for d in catalog_resp.json()["devices"]}
        assert set(devices) == {"air_sensor", "bench_lamp", "fan_speed", "emergency_buzzer"}
        assert devices["air_sensor"]["risk_tier"] == "low"
        assert devices["air_sensor"]["state"] == "418"
        assert devices["fan_speed"]["risk_tier"] == "medium"
        assert devices["fan_speed"]["attributes"] == {
            "value": 30,
            "min": 0,
            "max": 100,
            "step": 1,
            "unit": "%",
        }
        assert devices["emergency_buzzer"]["risk_tier"] == "high"


def test_sdk_execute_validates_actions_bounds_sensors_and_supports_dynamic_providers() -> None:
    bridge = AegisDeviceBridge(
        bridge_id="bench_bridge",
        bridge_token="tok_bench_777",
    )

    @bridge.device(
        external_id="co2_sensor",
        name="CO2 Sensor",
        control_type="sensor",
        risk_tier="low",
    )
    def _read_co2() -> DeviceState:
        return DeviceState(state="410", attributes={"value": 410, "unit": "ppm"})

    @bridge.device(
        external_id="lamp",
        name="Lamp",
        control_type="toggle",
        risk_tier="low",
        state="off",
        attributes={"value": False},
    )
    async def _exec_lamp(action: str, _value: object) -> DeviceState:
        on = action == "turn_on"
        return DeviceState(state="on" if on else "off", attributes={"value": on})

    @bridge.device(
        external_id="pwm_fan",
        name="PWM Fan",
        control_type="slider",
        risk_tier="low",
        state="0",
        min_value=0,
        max_value=100,
        step=1,
        unit="%",
    )
    def _exec_fan(_action: str, value: object) -> DeviceState:
        speed = int(float(value))  # type: ignore[arg-type]
        return DeviceState(state=str(speed), attributes={"value": speed})

    @bridge.device(
        external_id="alarm_reset",
        name="Alarm Reset",
        control_type="button",
        risk_tier="medium",
        state="ready",
    )
    def _exec_reset(_action: str, _value: object) -> DeviceState:
        return DeviceState(state="pressed", attributes={"last_action": "trigger"})

    hdr = {"Authorization": "Bearer tok_bench_777"}
    with TestClient(bridge.app) as client:
        # Unknown device -> 404
        assert (
            client.post(
                "/execute",
                headers=hdr,
                json={"external_id": "missing_device", "action": "turn_on"},
            ).status_code
            == 404
        )

        # Read-only sensor action -> 400
        assert (
            client.post(
                "/execute",
                headers=hdr,
                json={"external_id": "co2_sensor", "action": "turn_on"},
            ).status_code
            == 400
        )

        # Invalid action name, wrong bridge_id, incompatible control_type action -> 400
        for bad_payload in (
            {"external_id": "lamp", "action": "self_destruct"},
            {"bridge_id": "other_bridge", "external_id": "lamp", "action": "turn_on"},
            {"external_id": "lamp", "action": "set_value", "value": 50},
            {"external_id": "lamp", "action": "trigger"},
            {"external_id": "alarm_reset", "action": "set_value", "value": 1},
            {"external_id": "pwm_fan", "action": "set_value", "value": None},
            {"external_id": "pwm_fan", "action": "set_value", "value": True},
            {"external_id": "pwm_fan", "action": "set_value", "value": "fast"},
            {"external_id": "pwm_fan", "action": "set_value", "value": -1},
            {"external_id": "pwm_fan", "action": "set_value", "value": 101},
        ):
            r_bad = client.post("/execute", headers=hdr, json=bad_payload)
            assert r_bad.status_code == 400, f"Expected 400 for {bad_payload}, got {r_bad.status_code}"

        # Valid toggle execution (async callback) updates live /devices catalog
        r_lamp = client.post(
            "/execute",
            headers=hdr,
            json={
                "bridge_id": "bench_bridge",
                "device_id": "bench_bridge:lamp",
                "external_id": "lamp",
                "action": "turn_on",
                "value": None,
            },
        )
        assert r_lamp.status_code == 200
        assert r_lamp.json() == {
            "status": "ok",
            "device": {"external_id": "lamp", "state": "on", "attributes": {"value": True}},
        }

        # Valid slider execution preserves slider metadata (min/max/step/unit) alongside updated value
        r_fan = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "pwm_fan", "action": "set_value", "value": 65},
        )
        assert r_fan.status_code == 200
        assert r_fan.json()["device"] == {
            "external_id": "pwm_fan",
            "state": "65",
            "attributes": {"value": 65, "min": 0, "max": 100, "step": 1, "unit": "%"},
        }

        # Valid button trigger execution
        r_btn = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "alarm_reset", "action": "trigger"},
        )
        assert r_btn.status_code == 200
        assert r_btn.json()["device"]["state"] == "pressed"

        # GET /devices reflects updated states
        live_map = {d["external_id"]: d for d in client.get("/devices", headers=hdr).json()["devices"]}
        assert live_map["lamp"]["state"] == "on"
        assert live_map["pwm_fan"]["state"] == "65"
        assert live_map["alarm_reset"]["state"] == "pressed"

    # Dynamic catalog_provider + execute_handler seam (e.g. for Home Assistant or bus-scanned bridges)
    dynamic_states: dict[str, str] = {"light.study": "off", "sensor.outdoor": "29.1"}

    async def _dyn_catalog() -> list[dict[str, object]]:
        return [
            {
                "external_id": "light.study",
                "name": "Study Light",
                "area": "Study",
                "control_type": "toggle",
                "state": dynamic_states["light.study"],
                "attributes": {"brightness": 100},
                "risk_tier": "low",
            },
            {
                "external_id": "sensor.outdoor",
                "name": "Outdoor Temp",
                "area": "Garden",
                "control_type": "sensor",
                "state": dynamic_states["sensor.outdoor"],
                "attributes": {"unit": "°C"},
                "risk_tier": "low",
            },
        ]

    async def _dyn_execute(cmd: ExecuteCommand) -> DeviceState:
        if cmd.external_id not in dynamic_states:
            raise DeviceNotFoundError(f"Unknown entity '{cmd.external_id}'")
        if cmd.external_id.startswith("sensor."):
            raise BridgeActionError("Sensor entities are read-only")
        if cmd.action not in {"turn_on", "turn_off"}:
            raise BridgeActionError(f"Unsupported action '{cmd.action}'")
        dynamic_states[cmd.external_id] = "on" if cmd.action == "turn_on" else "off"
        return DeviceState(
            state=dynamic_states[cmd.external_id],
            attributes={"brightness": 100},
        )

    dyn_bridge = AegisDeviceBridge(
        bridge_id="dyn_bridge",
        bridge_token="tok_dyn_888",
        catalog_provider=_dyn_catalog,
        execute_handler=_dyn_execute,
    )
    dyn_hdr = {"Authorization": "Bearer tok_dyn_888"}
    with TestClient(dyn_bridge.app) as dyn_client:
        assert dyn_client.get("/health", headers=dyn_hdr).json()["device_count"] == 2
        assert len(dyn_client.get("/devices", headers=dyn_hdr).json()["devices"]) == 2
        assert (
            dyn_client.post(
                "/execute",
                headers=dyn_hdr,
                json={"external_id": "light.missing", "action": "turn_on"},
            ).status_code
            == 404
        )
        assert (
            dyn_client.post(
                "/execute",
                headers=dyn_hdr,
                json={"external_id": "sensor.outdoor", "action": "turn_on"},
            ).status_code
            == 400
        )
        ok_dyn = dyn_client.post(
            "/execute",
            headers=dyn_hdr,
            json={"external_id": "light.study", "action": "turn_on"},
        )
        assert ok_dyn.status_code == 200
        assert ok_dyn.json()["device"] == {
            "external_id": "light.study",
            "state": "on",
            "attributes": {"brightness": 100},
        }


@pytest.mark.asyncio
async def test_sdk_outbound_register_with_core_and_emit_alert_contracts() -> None:
    import json
    import httpx

    seen_requests: list[tuple[str, str, dict[str, str], dict[str, object] | None]] = []

    def _mock_core(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        seen_requests.append((request.method, str(request.url), dict(request.headers), body))
        if request.url.path == "/api/v1/owner/bridges":
            if request.headers.get("authorization") != "Bearer tok_owner_secret_555":
                return httpx.Response(401, json={"detail": "Unauthorized owner"})
            return httpx.Response(200, json={"bridge": {"bridge_id": "custom_lab", "device_count": 1}})
        if request.url.path == "/api/v1/owner/bridges/custom_lab/sync":
            if request.headers.get("authorization") != "Bearer tok_owner_secret_555":
                return httpx.Response(401, json={"detail": "Unauthorized owner"})
            return httpx.Response(200, json={"synced_count": 1})
        if request.url.path == "/api/v1/bridges/custom_lab/webhook":
            if request.headers.get("x-bridge-webhook-secret") != "wh_custom_secret_666":
                return httpx.Response(401, json={"detail": "Invalid webhook secret"})
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "alert_id": "alrt_test_01",
                    "bridge_id": "custom_lab",
                    "device_id": "custom_lab:cabinet_lock",
                    "severity": "critical",
                    "recipient_user_ids": ["owner"],
                },
            )
        return httpx.Response(404)

    bridge = AegisDeviceBridge(
        bridge_id="custom_lab",
        display_name="Custom Lab Node",
        bridge_token="br_custom_secret_444",
        webhook_secret="wh_custom_secret_666",
        base_url="http://custom-lab.local:9123",
        core_url="http://aegis-core.local:8000",
    )
    bridge.add_device(
        DeviceDefinition(
            external_id="cabinet_lock",
            name="Chốt khóa tủ",
            area="Phòng Lab",
            control_type="toggle",
            risk_tier="high",
            state="locked",
            attributes={"value": True, "locked": True},
        ),
        execute=lambda act, _v: DeviceState(
            state="locked" if act == "turn_on" else "unlocked",
            attributes={"value": act == "turn_on", "locked": act == "turn_on"},
        ),
    )

    transport = httpx.MockTransport(_mock_core)

    reg_res = await bridge.register_with_core(
        owner_token="tok_owner_secret_555",
        transport=transport,
    )
    assert reg_res["synced_count"] == 1
    assert len(seen_requests) == 2

    reg_method, reg_url, reg_hdrs, reg_body = seen_requests[0]
    assert reg_method == "POST"
    assert reg_url == "http://aegis-core.local:8000/api/v1/owner/bridges"
    assert reg_hdrs["authorization"] == "Bearer tok_owner_secret_555"
    assert reg_body is not None
    assert reg_body["bridge_id"] == "custom_lab"
    assert reg_body["display_name"] == "Custom Lab Node"
    assert reg_body["base_url"] == "http://custom-lab.local:9123"
    assert reg_body["bridge_token"] == "br_custom_secret_444"
    assert reg_body["webhook_secret"] == "wh_custom_secret_666"
    assert isinstance(reg_body["devices"], list) and len(reg_body["devices"]) == 1

    sync_method, sync_url, sync_hdrs, _ = seen_requests[1]
    assert sync_method == "POST"
    assert sync_url == "http://aegis-core.local:8000/api/v1/owner/bridges/custom_lab/sync"
    assert sync_hdrs["authorization"] == "Bearer tok_owner_secret_555"

    # Invalid severity or missing webhook secret fails fast before network I/O
    with pytest.raises(ValueError, match="severity"):
        await bridge.emit_alert(
            device_id="cabinet_lock",
            severity="fatal",  # type: ignore[arg-type]
            title="Invalid",
            transport=transport,
        )

    no_secret_bridge = AegisDeviceBridge(bridge_id="no_wh", bridge_token="tok_1", core_url="http://aegis-core.local:8000")
    with pytest.raises(ValueError, match="webhook_secret"):
        await no_secret_bridge.emit_alert(
            device_id="sensor_1",
            severity="info",
            title="Test",
            transport=transport,
        )

    alert_res = await bridge.emit_alert(
        device_id="cabinet_lock",
        severity="critical",
        title="Cảnh báo cạy tủ",
        message="Phát hiện rung chấn bất thường trên chốt khóa.",
        state="tamper",
        attributes={"locked": True, "tamper": True},
        transport=transport,
    )
    assert alert_res["alert_id"] == "alrt_test_01"
    assert len(seen_requests) == 3
    wh_method, wh_url, wh_hdrs, wh_body = seen_requests[2]
    assert wh_method == "POST"
    assert wh_url == "http://aegis-core.local:8000/api/v1/bridges/custom_lab/webhook"
    assert wh_hdrs["x-bridge-webhook-secret"] == "wh_custom_secret_666"
    assert wh_body == {
        "device_id": "cabinet_lock",
        "severity": "critical",
        "title": "Cảnh báo cạy tủ",
        "message": "Phát hiện rung chấn bất thường trên chốt khóa.",
        "state": "tamper",
        "attributes": {"locked": True, "tamper": True},
    }

    # Upstream failure never leaks secrets in exception string
    with pytest.raises(RuntimeError) as exc_info:
        await bridge.emit_alert(
            device_id="cabinet_lock",
            severity="warning",
            title="Bad Secret Test",
            webhook_secret="wrong_secret_should_not_leak",
            transport=transport,
        )
    assert "wrong_secret_should_not_leak" not in str(exc_info.value)
    assert "wh_custom_secret_666" not in str(exc_info.value)


def test_sdk_heartbeat_once_and_lifespan_background_loop_update_core_health_status(
    tmp_path: Path,
) -> None:
    import functools
    import time
    import httpx

    late_core_tx = LateBoundTransport()
    bridge = AegisDeviceBridge(
        bridge_id="hb_node",
        display_name="Heartbeat Bridge Node",
        bridge_token="br_hb_secret_101",
        owner_token="tok_owner_hb_secret",
        base_url="http://hb-node.local:9105",
        core_url="http://aegis-core.local",
        heartbeat_interval_seconds=0.05,
        core_transport=late_core_tx,
    )
    assert "tok_owner_hb_secret" not in repr(bridge)

    @bridge.device(
        external_id="status_led",
        name="Status LED",
        control_type="toggle",
        risk_tier="low",
        state="off",
        attributes={"value": False},
    )
    def _exec_led(action: str, _val: object) -> DeviceState:
        on = action == "turn_on"
        return DeviceState(state="on" if on else "off", attributes={"value": on})

    core_app = build_test_core_app(
        tmp_path,
        bridge_transport=httpx.ASGITransport(app=bridge.app),
        api_tokens="tok_owner_hb_secret:owner",
    )
    late_core_tx.target = httpx.ASGITransport(app=core_app)
    owner_hdr = {"Authorization": "Bearer tok_owner_hb_secret"}

    with TestClient(core_app) as core_client:
        assert core_client.portal is not None
        core_client.portal.call(functools.partial(bridge.register_with_core, sync=False))
        initial_bridges = core_client.get("/api/v1/owner/bridges", headers=owner_hdr).json()["bridges"]
        assert initial_bridges[0]["last_health_status"] == "unknown"

        with TestClient(bridge.app):
            deadline = time.monotonic() + 2.0
            status_now = "unknown"
            while time.monotonic() < deadline:
                status_now = (
                    core_client.get("/api/v1/owner/bridges", headers=owner_hdr)
                    .json()["bridges"][0]["last_health_status"]
                )
                if status_now == "ok":
                    break
                time.sleep(0.03)
            assert status_now == "ok"

        bridge.set_online(False)
        hb_off = core_client.portal.call(bridge.heartbeat_once)
        assert hb_off["reachable"] is False
        assert (
            core_client.get("/api/v1/owner/bridges", headers=owner_hdr)
            .json()["bridges"][0]["last_health_status"]
            == "unreachable"
        )

        bridge.set_online(True)
        hb_on = core_client.portal.call(bridge.heartbeat_once)
        assert hb_on["reachable"] is True
        assert (
            core_client.get("/api/v1/owner/bridges", headers=owner_hdr)
            .json()["bridges"][0]["last_health_status"]
            == "ok"
        )


@pytest.mark.asyncio
async def test_reference_custom_bridge_hardware_catalog_alerts_cli_and_zero_core_imports() -> None:
    import json
    import os
    import subprocess
    import sys
    import httpx

    import bridges.reference_custom_bridge as ref_pkg
    from bridges.reference_custom_bridge import ReferenceCustomBridge

    assert not hasattr(ref_pkg, "create_reference_custom_bridge")

    webhook_calls: list[dict[str, object]] = []

    def _mock_core_webhook(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-bridge-webhook-secret") == "wh_ref_secret_321"
        body = json.loads(request.content.decode("utf-8"))
        webhook_calls.append(body)
        return httpx.Response(200, json={"status": "ok", "alert_id": f"alrt_{len(webhook_calls)}"})

    ref = ReferenceCustomBridge(
        bridge_id="ref_workbench",
        bridge_token="br_ref_secret_123",
        webhook_secret="wh_ref_secret_321",
        core_url="http://aegis-core.local:8000",
    )
    hdr = {"Authorization": "Bearer br_ref_secret_123"}

    with TestClient(ref.app) as client:
        devs = {d["external_id"]: d for d in client.get("/devices", headers=hdr).json()["devices"]}
        assert set(devs) == {
            "co2_air_sensor",
            "workbench_lamp",
            "exhaust_fan_pwm",
            "document_vault_lock",
        }
        assert devs["co2_air_sensor"]["control_type"] == "sensor"
        assert devs["co2_air_sensor"]["risk_tier"] == "low"
        assert devs["co2_air_sensor"]["attributes"]["unit"] == "ppm"

        assert devs["workbench_lamp"]["control_type"] == "toggle"
        assert devs["workbench_lamp"]["risk_tier"] == "low"
        assert devs["workbench_lamp"]["state"] == "off"

        assert devs["exhaust_fan_pwm"]["control_type"] == "slider"
        assert devs["exhaust_fan_pwm"]["risk_tier"] == "low"
        assert devs["exhaust_fan_pwm"]["attributes"]["min"] == 0
        assert devs["exhaust_fan_pwm"]["attributes"]["max"] == 100
        assert devs["exhaust_fan_pwm"]["attributes"]["unit"] == "%"

        assert devs["document_vault_lock"]["control_type"] == "toggle"
        assert devs["document_vault_lock"]["risk_tier"] == "high"
        assert devs["document_vault_lock"]["state"] == "locked"
        assert devs["document_vault_lock"]["attributes"]["value"] is True
        assert devs["document_vault_lock"]["attributes"]["locked"] is True

        # Sensor rejects control actions with 400
        assert (
            client.post(
                "/execute",
                headers=hdr,
                json={"external_id": "co2_air_sensor", "action": "turn_on"},
            ).status_code
            == 400
        )

        # Actuate lamp, fan PWM, and vault lock over HTTP
        r_lamp = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "workbench_lamp", "action": "turn_on"},
        )
        assert r_lamp.status_code == 200
        assert r_lamp.json()["device"]["state"] == "on"

        r_fan = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "exhaust_fan_pwm", "action": "set_value", "value": 80},
        )
        assert r_fan.status_code == 200
        assert r_fan.json()["device"]["state"] == "80"
        assert r_fan.json()["device"]["attributes"]["value"] == 80

        r_vault_unlock = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "document_vault_lock", "action": "turn_off"},
        )
        assert r_vault_unlock.status_code == 200
        assert r_vault_unlock.json()["device"]["state"] == "unlocked"
        assert r_vault_unlock.json()["device"]["attributes"]["value"] is False
        assert r_vault_unlock.json()["device"]["attributes"]["locked"] is False

        r_vault_lock = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "document_vault_lock", "action": "turn_on"},
        )
        assert r_vault_lock.status_code == 200
        assert r_vault_lock.json()["device"]["state"] == "locked"
        assert r_vault_lock.json()["device"]["attributes"]["value"] is True
        assert r_vault_lock.json()["device"]["attributes"]["locked"] is True

        # Update CO2 reading above warning threshold + trigger vault tamper alert
        core_tx = httpx.MockTransport(_mock_core_webhook)
        await ref.update_co2_ppm(1450, transport=core_tx)
        await ref.emit_vault_tamper_alert(transport=core_tx)

        assert len(webhook_calls) == 2
        assert webhook_calls[0]["device_id"] == "co2_air_sensor"
        assert webhook_calls[0]["severity"] == "warning"
        assert webhook_calls[1]["device_id"] == "document_vault_lock"
        assert webhook_calls[1]["severity"] == "critical"
        assert webhook_calls[1]["state"] == "tamper"

        refreshed = {d["external_id"]: d for d in client.get("/devices", headers=hdr).json()["devices"]}
        assert refreshed["co2_air_sensor"]["state"] == "1450"
        assert refreshed["document_vault_lock"]["state"] == "tamper"

    repo_root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)
    env["AEGIS_BRIDGE_TOKEN"] = "cli_tok_secret_999"
    env["AEGIS_BRIDGE_WEBHOOK_SECRET"] = "cli_wh_secret_888"
    proc = subprocess.run(
        [sys.executable, "-m", "bridges.reference_custom_bridge", "--print-catalog"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    assert "cli_tok_secret_999" not in proc.stdout
    assert "cli_wh_secret_888" not in proc.stdout
    cli_payload = json.loads(proc.stdout)
    assert {d["external_id"] for d in cli_payload["devices"]} == {
        "co2_air_sensor",
        "workbench_lamp",
        "exhaust_fan_pwm",
        "document_vault_lock",
    }

    assert_zero_core_imports_in_bridges(repo_root)


def test_end_to_end_reference_bridge_with_assistant_core_chat_approvals_and_companion_ws_alerts(
    tmp_path: Path,
) -> None:
    import functools
    import json
    import httpx

    from bridges.reference_custom_bridge import ReferenceCustomBridge

    ref_bridge = ReferenceCustomBridge(
        bridge_id="custom_workbench",
        display_name="Bàn Kỹ thuật Tự chế ESP32",
        bridge_token="br_e2e_workbench_tok_701",
        webhook_secret="wh_e2e_workbench_sec_702",
        base_url="http://custom-workbench.local:9110",
        core_url="http://aegis-core.local",
    )

    def _mock_ollama(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content.decode("utf-8"))["messages"]
        last = messages[-1]
        last_text = str(last.get("content") or "")

        if last.get("role") == "tool":
            tool_blob = collect_trailing_tool_output(messages)
            reply = (
                "Nồng độ CO2 bàn kỹ thuật là 415 ppm và đèn bàn kỹ thuật đã được bật."
                if "415" in tool_blob
                else "Đã thực hiện thao tác trên thiết bị tự chế."
            )
            return chat_completion_response(reply, cmpl_id="cmpl-ref-tool")

        if "CHẤP THUẬN" in last_text:
            return chat_completion_response(
                "Đã mở chốt khóa tủ tài liệu mật sau khi bạn phê duyệt.",
                cmpl_id="cmpl-ref-appr",
            )

        low_u = last_text.lower()
        if "co2" in low_u:
            tcalls = [
                make_tool_call("call_ref_list", "list_connected_devices", {}),
                make_tool_call(
                    "call_ref_lamp",
                    "control_connected_device",
                    {"device_id": "custom_workbench:workbench_lamp", "action": "turn_on"},
                ),
            ]
        elif "tủ tài liệu" in low_u:
            tcalls = [
                make_tool_call(
                    "call_ref_vault",
                    "control_connected_device",
                    {"device_id": "custom_workbench:document_vault_lock", "action": "turn_off"},
                )
            ]
        else:
            tcalls = []
        return tool_calls_response(tcalls, cmpl_id="cmpl-ref-req")

    core_app = build_test_core_app(
        tmp_path,
        bridge_transport=httpx.ASGITransport(app=ref_bridge.app),
        llm_handler=_mock_ollama,
    )

    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}
    bob_hdr = {"Authorization": "Bearer tok_bob"}
    core_asgi_transport = httpx.ASGITransport(app=core_app)

    with TestClient(core_app) as client:
        assert client.portal is not None

        # 1. Self-register & pull-sync Reference Custom Bridge directly into Assistant Core over HTTP
        reg_summary = client.portal.call(
            functools.partial(
                ref_bridge.register_with_core,
                owner_token="tok_owner",
                transport=core_asgi_transport,
            )
        )
        assert reg_summary["synced_count"] == 4

        # Secrets remain completely redacted on Owner Console API
        owner_bridges_resp = client.get("/api/v1/owner/bridges", headers=owner_hdr)
        assert owner_bridges_resp.status_code == 200
        assert "br_e2e_workbench_tok_701" not in owner_bridges_resp.text
        assert "wh_e2e_workbench_sec_702" not in owner_bridges_resp.text

        health_check = client.post(
            "/api/v1/owner/bridges/custom_workbench/health",
            headers=owner_hdr,
        )
        assert health_check.status_code == 200
        assert health_check.json()["reachable"] is True

        # 2. Owner grants Alice access to 'Phòng kỹ thuật' + HIGH 'document_vault_lock'; Bob gets nothing
        pol_resp = client.put(
            "/api/v1/owner/bridges/access-policy/alice",
            headers=owner_hdr,
            json={
                "areas": ["Phòng kỹ thuật"],
                "device_ids": ["custom_workbench:document_vault_lock"],
            },
        )
        assert pol_resp.status_code == 200

        # Alice's Aegis dynamic device catalog contains all 4 schemas & risk tiers
        alice_catalog = {
            d["external_id"]: d
            for d in client.get("/api/v1/devices/connected", headers=alice_hdr).json()["devices"]
        }
        assert set(alice_catalog) == {
            "co2_air_sensor",
            "workbench_lamp",
            "exhaust_fan_pwm",
            "document_vault_lock",
        }
        assert alice_catalog["document_vault_lock"]["risk_tier"] == "high"
        assert client.get("/api/v1/devices/connected", headers=bob_hdr).json()["devices"] == []

        # 3. Unauthorized Bob gets 403 + denied Receipt BEFORE reaching the custom bridge
        bob_denied = client.post(
            "/api/v1/devices/connected/custom_workbench:document_vault_lock/action",
            headers=bob_hdr,
            json={"action": "turn_on", "session_id": "bob_unauth_sess"},
        )
        assert bob_denied.status_code == 403
        assert ref_bridge.board.vault_locked is True

        # 4. Alice controls LOW slider (exhaust_fan_pwm -> 75%) immediately via REST
        fan_res = client.post(
            "/api/v1/devices/connected/custom_workbench:exhaust_fan_pwm/action",
            headers=alice_hdr,
            json={"action": "set_value", "value": 75, "session_id": "alice_fan_sess"},
        )
        assert fan_res.status_code == 200
        assert fan_res.json()["device"]["state"] == "75"
        assert ref_bridge.board.fan_pwm_percent == 75

        # 5. Alice reads CO2 sensor & turns on LOW workbench_lamp via natural-language Chat
        chat_low = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={
                "message": "Kiểm tra nồng độ CO2 và bật đèn bàn kỹ thuật giúp tôi.",
                "session_id": "alice_chat_low",
            },
        )
        assert chat_low.status_code == 200
        assert "415" in chat_low.json()["reply"]
        assert ref_bridge.board.lamp_on is True

        # 6. HIGH document_vault_lock pauses at 202 Approval Request, unlocks ONLY after approval
        chat_high = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={
                "message": "Mở chốt khóa tủ tài liệu mật cho tôi.",
                "session_id": "alice_chat_vault",
            },
        )
        assert chat_high.status_code == 202
        high_data = chat_high.json()
        assert high_data["status"] == "pending_approval"
        appr_id = high_data["approval_request"]["approval_id"]
        assert ref_bridge.board.vault_locked is True

        decide_ok = client.post(
            f"/api/v1/approvals/{appr_id}/decide",
            headers=alice_hdr,
            json={"decision": "approve", "reason": "Xác thực mở tủ tài liệu"},
        )
        assert decide_ok.status_code == 200
        assert ref_bridge.board.vault_locked is False
        assert (
            client.get(
                "/api/v1/devices/connected/custom_workbench:document_vault_lock",
                headers=alice_hdr,
            ).json()["device"]["state"]
            == "unlocked"
        )

        register_test_companion_devices(
            client,
            (
                (alice_hdr, "phone_alice", "Alice Aegis Phone"),
                (bob_hdr, "phone_bob", "Bob Aegis Phone"),
            ),
        )

        with (
            client.websocket_connect(
                "/api/v1/companion/ws?device_id=phone_alice&token=tok_alice"
            ) as ws_alice,
            client.websocket_connect(
                "/api/v1/companion/ws?device_id=phone_bob&token=tok_bob"
            ) as ws_bob,
        ):
            tamper_resp = client.portal.call(
                functools.partial(
                    ref_bridge.emit_vault_tamper_alert,
                    transport=core_asgi_transport,
                )
            )
            assert tamper_resp["status"] == "ok"

            alice_alert = ws_alice.receive_json()
            assert alice_alert["type"] == "bridge.alert.v1"
            assert alice_alert["bridge_id"] == "custom_workbench"
            assert alice_alert["device_id"] == "custom_workbench:document_vault_lock"
            assert alice_alert["severity"] == "critical"

            co2_resp = client.portal.call(
                functools.partial(
                    ref_bridge.update_co2_ppm,
                    1520,
                    transport=core_asgi_transport,
                )
            )
            assert co2_resp is not None and co2_resp["status"] == "ok"

            alice_co2_alert = ws_alice.receive_json()
            assert alice_co2_alert["type"] == "bridge.alert.v1"
            assert alice_co2_alert["device_id"] == "custom_workbench:co2_air_sensor"
            assert alice_co2_alert["severity"] == "warning"

            # Unauthorized Bob received zero alert frames on WS and zero persisted alerts
            ws_bob.send_json({"type": "ping"})
            assert ws_bob.receive_json() == {"type": "pong"}
            assert client.get("/api/v1/devices/alerts", headers=bob_hdr).json()["alerts"] == []

        # 8. Bridge offline fault-isolation: Assistant Core stays 100% healthy & audit chain verifies
        ref_bridge.set_online(False)
        offline_check = client.post(
            "/api/v1/owner/bridges/custom_workbench/health",
            headers=owner_hdr,
        )
        assert offline_check.status_code == 200
        assert offline_check.json()["reachable"] is False

        audit_verify = client.get("/api/v1/audit/verify", headers=owner_hdr)
        assert audit_verify.status_code == 200
        assert audit_verify.json()["valid"] is True


def test_sdk_device_schedule_protocol_capability_auth_validation_and_crud() -> None:
    from bridges.sdk import (
        DeviceSchedule,
        DeviceScheduleCreate,
        DeviceScheduleUpdate,
        ScheduleNotFoundError,
    )

    # 1. Default bridge without schedule handlers reports supports_schedules=False and returns 501
    plain_bridge = AegisDeviceBridge(
        bridge_id="plain_node",
        bridge_token="tok_plain_sched_111",
    )

    @plain_bridge.device(
        external_id="desk_lamp",
        name="Đèn bàn",
        control_type="toggle",
        risk_tier="low",
        state="off",
    )
    def _exec_plain(action: str, _val: object) -> DeviceState:
        return DeviceState(state="on" if action == "turn_on" else "off")

    plain_hdr = {"Authorization": "Bearer tok_plain_sched_111"}
    with TestClient(plain_bridge.app) as client:
        h = client.get("/health", headers=plain_hdr)
        assert h.status_code == 200
        assert h.json()["supports_schedules"] is False
        d_plain = client.get("/devices", headers=plain_hdr)
        assert d_plain.status_code == 200
        assert d_plain.json()["supports_schedules"] is False
        assert client.get("/devices/desk_lamp/schedules").status_code == 401
        assert client.get("/devices/desk_lamp/schedules", headers=plain_hdr).status_code == 501
        assert (
            client.post(
                "/devices/desk_lamp/schedules",
                headers=plain_hdr,
                json={"time": "18:30", "repeat_mode": "once", "action": "turn_on"},
            ).status_code
            == 501
        )
        assert (
            client.patch(
                "/devices/desk_lamp/schedules/sched_1",
                headers=plain_hdr,
                json={"enabled": False},
            ).status_code
            == 501
        )
        assert (
            client.delete("/devices/desk_lamp/schedules/sched_1", headers=plain_hdr).status_code
            == 501
        )

    # 2. Schedule-capable bridge validates auth, online state, schema, control bounds, and executes CRUD
    stored: dict[str, dict[str, DeviceSchedule]] = {}
    seq = 0

    async def _list_schedules(external_id: str) -> list[DeviceSchedule]:
        return list(stored.get(external_id, {}).values())

    async def _create_schedule(external_id: str, payload: DeviceScheduleCreate) -> DeviceSchedule:
        nonlocal seq
        seq += 1
        sid = f"sched_{seq}"
        item = DeviceSchedule(
            schedule_id=sid,
            device_id=f"sched_node:{external_id}",
            label=payload.label,
            enabled=payload.enabled,
            time=payload.time,
            repeat_mode=payload.repeat_mode,
            weekdays=list(payload.weekdays),
            action=payload.action,
            value=payload.value,
            next_run_hint=f"next:{payload.time}",
        )
        stored.setdefault(external_id, {})[sid] = item
        return item

    async def _update_schedule(
        external_id: str,
        schedule_id: str,
        payload: DeviceScheduleUpdate,
    ) -> DeviceSchedule:
        bucket = stored.get(external_id, {})
        existing = bucket.get(schedule_id)
        if existing is None:
            raise ScheduleNotFoundError(f"Schedule '{schedule_id}' not found")
        merged = existing.model_dump()
        patch = payload.model_dump(exclude_unset=True)
        merged.update(patch)
        updated = DeviceSchedule.model_validate(merged)
        bucket[schedule_id] = updated
        return updated

    async def _delete_schedule(external_id: str, schedule_id: str) -> bool:
        bucket = stored.get(external_id, {})
        if schedule_id not in bucket:
            raise ScheduleNotFoundError(f"Schedule '{schedule_id}' not found")
        del bucket[schedule_id]
        return True

    sched_bridge = AegisDeviceBridge(
        bridge_id="sched_node",
        bridge_token="tok_sched_secret_222",
        list_schedules_handler=_list_schedules,
        create_schedule_handler=_create_schedule,
        update_schedule_handler=_update_schedule,
        delete_schedule_handler=_delete_schedule,
    )

    @sched_bridge.device(
        external_id="lamp",
        name="Đèn phòng khách",
        control_type="toggle",
        risk_tier="low",
        state="off",
    )
    def _exec_lamp(action: str, _val: object) -> DeviceState:
        return DeviceState(state="on" if action == "turn_on" else "off")

    @sched_bridge.device(
        external_id="ac_temp",
        name="Điều hòa",
        control_type="slider",
        risk_tier="medium",
        state="25",
        min_value=16,
        max_value=30,
        step=1,
        unit="°C",
    )
    def _exec_ac(_action: str, val: object) -> DeviceState:
        return DeviceState(state=str(val), attributes={"value": val})

    @sched_bridge.device(
        external_id="temp_sensor",
        name="Cảm biến nhiệt độ",
        control_type="sensor",
        risk_tier="low",
    )
    def _read_temp() -> DeviceState:
        return DeviceState(state="26")

    hdr = {"Authorization": "Bearer tok_sched_secret_222"}
    with TestClient(sched_bridge.app) as client:
        health = client.get("/health", headers=hdr)
        assert health.status_code == 200
        assert health.json()["supports_schedules"] is True
        d_sched = client.get("/devices", headers=hdr)
        assert d_sched.status_code == 200
        assert d_sched.json()["supports_schedules"] is True

        # Auth check on all 4 schedule routes
        for method, path, body in (
            ("GET", "/devices/lamp/schedules", None),
            ("POST", "/devices/lamp/schedules", {"time": "18:30", "repeat_mode": "once", "action": "turn_on"}),
            ("PATCH", "/devices/lamp/schedules/sched_1", {"enabled": False}),
            ("DELETE", "/devices/lamp/schedules/sched_1", None),
        ):
            unauth = client.request(method, path, json=body)
            assert unauth.status_code == 401
            assert "tok_sched_secret_222" not in unauth.text

        # Strict validation failures -> 400
        bad_payloads = [
            {"time": "25:00", "repeat_mode": "once", "action": "turn_on"},
            {"time": "7:30", "repeat_mode": "once", "action": "turn_on"},
            {"time": "18:30", "repeat_mode": "daily", "action": "turn_on"},
            {"time": "18:30", "repeat_mode": "weekly", "weekdays": [], "action": "turn_on"},
            {"time": "18:30", "repeat_mode": "weekly", "weekdays": ["funday"], "action": "turn_on"},
            {"time": "18:30", "repeat_mode": "once", "action": "set_value"},
            {"time": "18:30", "repeat_mode": "once", "action": "fly"},
        ]
        for bad in bad_payloads:
            resp = client.post("/devices/lamp/schedules", headers=hdr, json=bad)
            assert resp.status_code == 400, f"Expected 400 for {bad}, got {resp.status_code}: {resp.text}"

        # Sensor rejected with 400; out-of-bounds slider value rejected with 400; unknown device -> 404
        assert (
            client.post(
                "/devices/temp_sensor/schedules",
                headers=hdr,
                json={"time": "08:00", "repeat_mode": "once", "action": "turn_on"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/devices/ac_temp/schedules",
                headers=hdr,
                json={"time": "22:00", "repeat_mode": "once", "action": "set_value", "value": 40},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/devices/missing_dev/schedules",
                headers=hdr,
                json={"time": "08:00", "repeat_mode": "once", "action": "turn_on"},
            ).status_code
            == 404
        )

        # Create weekly schedule on toggle + once schedule on slider
        created = client.post(
            "/devices/lamp/schedules",
            headers=hdr,
            json={
                "label": "Bật đèn tối",
                "enabled": True,
                "time": "18:30",
                "repeat_mode": "weekly",
                "weekdays": ["fri", "mon", "mon"],
                "action": "turn_on",
            },
        )
        assert created.status_code == 201
        sched = created.json()["schedule"]
        assert sched["schedule_id"] == "sched_1"
        assert sched["device_id"] == "sched_node:lamp"
        assert sched["weekdays"] == ["mon", "fri"]
        assert sched["enabled"] is True

        ac_created = client.post(
            "/devices/ac_temp/schedules",
            headers=hdr,
            json={
                "label": "Ngủ đêm",
                "time": "22:15",
                "repeat_mode": "once",
                "action": "set_value",
                "value": 26,
            },
        )
        assert ac_created.status_code == 201
        assert ac_created.json()["schedule"]["value"] == 26
        assert ac_created.json()["schedule"]["weekdays"] == []

        # List schedules
        listed = client.get("/devices/lamp/schedules", headers=hdr)
        assert listed.status_code == 200
        assert len(listed.json()["schedules"]) == 1
        assert listed.json()["schedules"][0]["schedule_id"] == "sched_1"

        # Patch schedule (toggle enabled + change time)
        patched = client.patch(
            "/devices/lamp/schedules/sched_1",
            headers=hdr,
            json={"enabled": False, "time": "19:00"},
        )
        assert patched.status_code == 200
        assert patched.json()["schedule"]["enabled"] is False
        assert patched.json()["schedule"]["time"] == "19:00"

        # Patch unknown schedule -> 404; empty patch -> 400
        assert (
            client.patch(
                "/devices/lamp/schedules/missing_sched",
                headers=hdr,
                json={"enabled": True},
            ).status_code
            == 404
        )
        assert (
            client.patch("/devices/lamp/schedules/sched_1", headers=hdr, json={}).status_code
            == 400
        )

        # Delete schedule -> 200, second delete -> 404
        deleted = client.delete("/devices/lamp/schedules/sched_1", headers=hdr)
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert (
            client.delete("/devices/lamp/schedules/sched_1", headers=hdr).status_code == 404
        )
        assert client.get("/devices/lamp/schedules", headers=hdr).json()["schedules"] == []

        # Offline bridge -> 503 on schedule endpoints too
        sched_bridge.set_online(False)
        assert client.get("/devices/lamp/schedules", headers=hdr).status_code == 503
        sched_bridge.set_online(True)


def test_core_to_sdk_bridge_end_to_end_device_schedule_flow(tmp_path: Path) -> None:
    import functools
    import httpx
    from bridges.sdk import (
        DeviceSchedule,
        DeviceScheduleCreate,
        DeviceScheduleUpdate,
        ScheduleNotFoundError,
    )

    assert_zero_core_imports_in_bridges(Path(__file__).resolve().parents[1])

    schedules_map: dict[str, dict[str, DeviceSchedule]] = {}
    counter = 0

    def _list_s(ext: str) -> list[DeviceSchedule]:
        return list(schedules_map.get(ext, {}).values())

    def _create_s(ext: str, payload: DeviceScheduleCreate) -> DeviceSchedule:
        nonlocal counter
        counter += 1
        sid = f"sdk_sched_{counter}"
        item = DeviceSchedule(
            schedule_id=sid,
            device_id=f"sdk_sched_bridge:{ext}",
            label=payload.label,
            enabled=payload.enabled,
            time=payload.time,
            repeat_mode=payload.repeat_mode,
            weekdays=list(payload.weekdays),
            action=payload.action,
            value=payload.value,
        )
        schedules_map.setdefault(ext, {})[sid] = item
        return item

    def _update_s(ext: str, sid: str, payload: DeviceScheduleUpdate) -> DeviceSchedule:
        bucket = schedules_map.get(ext, {})
        if sid not in bucket:
            raise ScheduleNotFoundError(f"Schedule '{sid}' not found")
        merged = bucket[sid].model_dump()
        merged.update(payload.model_dump(exclude_unset=True))
        updated = DeviceSchedule.model_validate(merged)
        bucket[sid] = updated
        return updated

    def _delete_s(ext: str, sid: str) -> bool:
        bucket = schedules_map.get(ext, {})
        if sid not in bucket:
            raise ScheduleNotFoundError(f"Schedule '{sid}' not found")
        del bucket[sid]
        return True

    bridge = AegisDeviceBridge(
        bridge_id="sdk_sched_bridge",
        display_name="SDK Schedule Bridge",
        bridge_token="tok_sdk_sched_e2e",
        base_url="http://sdk-sched.local",
        list_schedules_handler=_list_s,
        create_schedule_handler=_create_s,
        update_schedule_handler=_update_s,
        delete_schedule_handler=_delete_s,
    )

    @bridge.device(
        external_id="desk_lamp",
        name="Đèn bàn",
        area="Phòng làm việc",
        control_type="toggle",
        risk_tier="low",
        state="off",
    )
    def _lamp(action: str, _v: object) -> DeviceState:
        return DeviceState(state="on" if action == "turn_on" else "off")

    @bridge.device(
        external_id="door_lock",
        name="Khóa cửa",
        area="Phòng làm việc",
        control_type="toggle",
        risk_tier="high",
        state="locked",
    )
    def _lock(action: str, _v: object) -> DeviceState:
        return DeviceState(state="unlocked" if action == "turn_on" else "locked")

    core_app = build_test_core_app(
        tmp_path,
        bridge_transport=httpx.ASGITransport(app=bridge.app),
    )
    core_asgi_transport = httpx.ASGITransport(app=core_app)
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}

    with TestClient(core_app) as client:
        reg = client.portal.call(
            functools.partial(
                bridge.register_with_core,
                owner_token="tok_owner",
                core_url="http://core.local",
                transport=core_asgi_transport,
            )
        )
        assert reg["bridge"]["supports_schedules"] is True

        assert (
            client.put(
                "/api/v1/owner/bridges/access-policy/alice",
                headers=owner_hdr,
                json={"bridge_ids": ["sdk_sched_bridge"]},
            ).status_code
            == 200
        )

        # ConnectedDeviceDTO exposes supports_schedules=True immediately after register_with_core
        devs = {
            d["device_id"]: d
            for d in client.get("/api/v1/devices/connected", headers=alice_hdr).json()["devices"]
        }
        assert devs["sdk_sched_bridge:desk_lamp"]["supports_schedules"] is True

        # Create -> List -> Patch -> Delete end-to-end across Core -> SDK Bridge
        c = client.post(
            "/api/v1/devices/connected/sdk_sched_bridge:desk_lamp/schedules",
            headers=alice_hdr,
            json={
                "label": "Sáng đi làm",
                "time": "07:00",
                "repeat_mode": "weekly",
                "weekdays": ["mon", "tue", "wed", "thu", "fri"],
                "action": "turn_on",
            },
        )
        assert c.status_code == 201
        sid = c.json()["schedule"]["schedule_id"]

        ls = client.get(
            "/api/v1/devices/connected/sdk_sched_bridge:desk_lamp/schedules",
            headers=alice_hdr,
        )
        assert ls.status_code == 200
        assert ls.json()["supports_schedules"] is True
        assert [s["schedule_id"] for s in ls.json()["schedules"]] == [sid]

        up = client.patch(
            f"/api/v1/devices/connected/sdk_sched_bridge:desk_lamp/schedules/{sid}",
            headers=alice_hdr,
            json={"enabled": False},
        )
        assert up.status_code == 200
        assert up.json()["schedule"]["enabled"] is False

        dl = client.delete(
            f"/api/v1/devices/connected/sdk_sched_bridge:desk_lamp/schedules/{sid}",
            headers=alice_hdr,
        )
        assert dl.status_code == 200
        assert dl.json()["deleted"] is True

        # HIGH risk door_lock blocked deterministically at Core before reaching SDK bridge
        blocked = client.post(
            "/api/v1/devices/connected/sdk_sched_bridge:door_lock/schedules",
            headers=alice_hdr,
            json={"time": "08:00", "repeat_mode": "once", "action": "turn_on"},
        )
        assert blocked.status_code == 403
        assert schedules_map.get("door_lock") is None

        # Re-register bridge without supports_schedules and sync ONLY (no /health) -> GET /devices propagates True
        client.post(
            "/api/v1/owner/bridges",
            headers=owner_hdr,
            json={
                "bridge_id": "sdk_sched_bridge",
                "display_name": "SDK Schedule Bridge",
                "base_url": "http://sdk-sched.local",
                "bridge_token": "tok_sdk_sched_e2e",
                "supports_schedules": False,
            },
        )
        sync_only = client.post("/api/v1/owner/bridges/sdk_sched_bridge/sync", headers=owner_hdr)
        assert sync_only.status_code == 200
        assert sync_only.json()["bridge"]["supports_schedules"] is True
        assert all(d["supports_schedules"] is True for d in sync_only.json()["devices"])

        assert client.get("/api/v1/audit/verify", headers=owner_hdr).json()["valid"] is True


def test_sdk_onboarding_models_routes_discovery_hints_and_error_handling() -> None:
    from bridges.sdk import (
        DiscoveryHint,
        OnboardingField,
        OnboardingFlowNotFoundError,
        OnboardingMenuOption,
        OnboardingOption,
        OnboardingStartRequest,
        OnboardingStep,
        OnboardingSubmitRequest,
    )

    # Model validation checks
    with pytest.raises(ValueError, match="matcher"):
        DiscoveryHint(transport="wifi", handler="cast", label="Cast")

    with pytest.raises(ValueError, match="transport"):
        DiscoveryHint(
            transport="zigbee",  # type: ignore[arg-type]
            handler="z2m",
            label="Zigbee",
            mdns_services=["_zigbee._tcp."],
        )

    wifi_hint = DiscoveryHint(
        transport="wifi",
        handler="cast",
        label="Google Cast",
        mdns_services=["_googlecast._tcp."],
        ssdp_terms=["urn:dial-multiscreen-org:service:dial"],
    )
    ble_hint = DiscoveryHint(
        transport="bluetooth",
        handler="ble_lamp",
        label="BLE Smart Lamp",
        ble_service_uuids=["0000fcd2-0000-1000-8000-00805f9b34fb"],
        ble_name_prefixes=["AegisLamp_"],
    )
    assert wifi_hint.handler == "cast"
    assert ble_hint.ble_name_prefixes == ["AegisLamp_"]

    # 1. Default bridge without onboarding handlers reports supports_onboarding=False and returns 501
    plain_bridge = AegisDeviceBridge(
        bridge_id="plain_no_onb",
        bridge_token="tok_plain_onb_1",
    )
    plain_hdr = {"Authorization": "Bearer tok_plain_onb_1"}
    with TestClient(plain_bridge.app) as client:
        h = client.get("/health", headers=plain_hdr)
        assert h.status_code == 200
        assert h.json()["supports_onboarding"] is False
        assert h.json()["discovery_hints"] == []

        d = client.get("/devices", headers=plain_hdr)
        assert d.status_code == 200
        assert d.json()["supports_onboarding"] is False
        assert d.json()["discovery_hints"] == []

        assert client.get("/onboarding/options", headers=plain_hdr).status_code == 501
        assert (
            client.post(
                "/onboarding/flows",
                headers=plain_hdr,
                json={"handler": "cast"},
            ).status_code
            == 501
        )
        assert (
            client.post(
                "/onboarding/flows/flow_1",
                headers=plain_hdr,
                json={"user_input": {}},
            ).status_code
            == 501
        )
        assert client.delete("/onboarding/flows/flow_1", headers=plain_hdr).status_code == 501

    # 2. Onboarding-capable bridge with multi-step flow, menu, validation error, completion & cancel
    active_flows: dict[str, dict[str, object]] = {}
    flow_seq = 0

    async def _list_options() -> list[OnboardingOption]:
        return [
            OnboardingOption(
                handler="cast",
                label="Google Cast",
                description="Kết nối loa/TV hỗ trợ Cast qua Wi-Fi",
                transports=["wifi"],
                discovered=True,
                flow_id="disc_flow_01",
                host="192.168.1.50",
            ),
            OnboardingOption(
                handler="ble_lamp",
                label="BLE Smart Lamp",
                description="Đèn BLE cục bộ",
                transports=["bluetooth"],
            ),
        ]

    async def _start_flow(req: OnboardingStartRequest) -> OnboardingStep:
        nonlocal flow_seq
        if req.handler not in {"cast", "ble_lamp"}:
            raise ValueError(f"Unsupported onboarding handler '{req.handler}'")
        flow_seq += 1
        fid = req.flow_id or f"flow_{flow_seq}"
        active_flows[fid] = {"handler": req.handler, "stage": "menu", "discovery": req.discovery_data}
        return OnboardingStep(
            flow_id=fid,
            handler=req.handler,
            step_type="menu",
            step_id="choose_mode",
            title="Chọn phương thức kết nối",
            menu_options=[
                OnboardingMenuOption(id="local_ip", label="Nhập địa chỉ cục bộ"),
                OnboardingMenuOption(id="cloud_oauth", label="Đăng nhập tài khoản"),
            ],
        )

    async def _submit_flow(flow_id: str, req: OnboardingSubmitRequest) -> OnboardingStep:
        state = active_flows.get(flow_id)
        if state is None:
            raise OnboardingFlowNotFoundError(f"Onboarding flow '{flow_id}' not found")
        handler = str(state["handler"])
        if state["stage"] == "menu":
            choice = req.next_step_id or str(req.user_input.get("next_step_id") or "")
            if choice == "local_ip":
                state["stage"] = "form"
                return OnboardingStep(
                    flow_id=flow_id,
                    handler=handler,
                    step_type="form",
                    step_id="configure_host",
                    title="Cấu hình thiết bị",
                    fields=[
                        OnboardingField(
                            name="host",
                            label="Địa chỉ IP",
                            field_type="text",
                            required=True,
                            default="192.168.1.50",
                        ),
                        OnboardingField(
                            name="pin",
                            label="Mã PIN",
                            field_type="password",
                            required=True,
                        ),
                    ],
                )
            raise ValueError(f"Invalid menu option '{choice}'")

        pin = str(req.user_input.get("pin") or "")
        if pin != "1234":
            return OnboardingStep(
                flow_id=flow_id,
                handler=handler,
                step_type="form",
                step_id="configure_host",
                title="Cấu hình thiết bị",
                fields=[
                    OnboardingField(name="host", label="Địa chỉ IP", field_type="text", required=True),
                    OnboardingField(name="pin", label="Mã PIN", field_type="password", required=True),
                ],
                errors={"pin": "invalid_pin"},
            )
        del active_flows[flow_id]
        return OnboardingStep(
            flow_id=flow_id,
            handler=handler,
            step_type="create_entry",
            title="Hoàn tất kết nối",
            entry_title="Living Room Lamp",
            created_device_ids=[f"{handler}_01"],
        )

    async def _cancel_flow(flow_id: str) -> bool:
        if flow_id not in active_flows:
            return False
        del active_flows[flow_id]
        return True

    onb_bridge = AegisDeviceBridge(
        bridge_id="onb_sdk_bridge",
        display_name="Onboarding SDK Bridge",
        bridge_token="tok_onb_sdk_2",
        discovery_hints=[wifi_hint, ble_hint],
        list_onboarding_options_handler=_list_options,
        start_onboarding_handler=_start_flow,
        submit_onboarding_handler=_submit_flow,
        cancel_onboarding_handler=_cancel_flow,
    )
    assert onb_bridge.supports_onboarding is True
    assert len(onb_bridge.discovery_hints) == 2

    hdr = {"Authorization": "Bearer tok_onb_sdk_2"}
    with TestClient(onb_bridge.app) as client:
        # Unauthenticated onboarding calls rejected with 401
        assert client.get("/onboarding/options").status_code == 401
        assert client.post("/onboarding/flows", json={"handler": "cast"}).status_code == 401

        # /health and /devices advertise supports_onboarding=True and discovery_hints
        h_ok = client.get("/health", headers=hdr)
        assert h_ok.status_code == 200
        assert h_ok.json()["supports_onboarding"] is True
        assert len(h_ok.json()["discovery_hints"]) == 2

        d_ok = client.get("/devices", headers=hdr)
        assert d_ok.status_code == 200
        assert d_ok.json()["supports_onboarding"] is True
        assert [x["handler"] for x in d_ok.json()["discovery_hints"]] == ["cast", "ble_lamp"]

        # GET /onboarding/options
        opts = client.get("/onboarding/options", headers=hdr)
        assert opts.status_code == 200
        assert opts.json()["bridge_id"] == "onb_sdk_bridge"
        assert [o["handler"] for o in opts.json()["options"]] == ["cast", "ble_lamp"]
        assert opts.json()["options"][0]["discovered"] is True

        # Start flow -> menu step
        started = client.post(
            "/onboarding/flows",
            headers=hdr,
            json={"handler": "cast", "discovery_data": {"host": "192.168.1.50"}},
        )
        assert started.status_code == 200
        step1 = started.json()["step"]
        assert step1["step_type"] == "menu"
        fid = step1["flow_id"]
        assert [m["id"] for m in step1["menu_options"]] == ["local_ip", "cloud_oauth"]

        # Advance menu -> form step
        step2_resp = client.post(
            f"/onboarding/flows/{fid}",
            headers=hdr,
            json={"next_step_id": "local_ip"},
        )
        assert step2_resp.status_code == 200
        step2 = step2_resp.json()["step"]
        assert step2["step_type"] == "form"
        assert [f["name"] for f in step2["fields"]] == ["host", "pin"]

        # Wrong PIN -> form step with inline field error
        err_resp = client.post(
            f"/onboarding/flows/{fid}",
            headers=hdr,
            json={"user_input": {"host": "192.168.1.50", "pin": "0000"}},
        )
        assert err_resp.status_code == 200
        assert err_resp.json()["step"]["errors"] == {"pin": "invalid_pin"}

        # Valid PIN -> create_entry
        done_resp = client.post(
            f"/onboarding/flows/{fid}",
            headers=hdr,
            json={"user_input": {"host": "192.168.1.50", "pin": "1234"}},
        )
        assert done_resp.status_code == 200
        assert done_resp.json()["step"]["step_type"] == "create_entry"
        assert done_resp.json()["step"]["entry_title"] == "Living Room Lamp"

        # Unknown flow_id -> 404
        assert (
            client.post(
                "/onboarding/flows/missing_flow",
                headers=hdr,
                json={"user_input": {}},
            ).status_code
            == 404
        )
        assert client.delete("/onboarding/flows/missing_flow", headers=hdr).status_code == 404

        # Start another flow and cancel it -> 200 cancelled=True
        started2 = client.post("/onboarding/flows", headers=hdr, json={"handler": "ble_lamp"})
        assert started2.status_code == 200
        fid2 = started2.json()["step"]["flow_id"]
        cancelled = client.delete(f"/onboarding/flows/{fid2}", headers=hdr)
        assert cancelled.status_code == 200
        assert cancelled.json() == {"status": "ok", "cancelled": True, "flow_id": fid2}

        # Offline bridge -> 503 on onboarding routes
        onb_bridge.set_online(False)
        assert client.get("/onboarding/options", headers=hdr).status_code == 503
        onb_bridge.set_online(True)


def test_sdk_onboarding_bridge_registers_matches_completes_and_autosyncs_via_assistant_core(
    tmp_path: Path,
) -> None:
    import functools
    import httpx

    from bridges.sdk import (
        DiscoveryHint,
        OnboardingField,
        OnboardingFlowNotFoundError,
        OnboardingOption,
        OnboardingStartRequest,
        OnboardingStep,
        OnboardingSubmitRequest,
    )

    assert_zero_core_imports_in_bridges(Path(__file__).resolve().parents[1])

    paired_devices: list[DeviceDefinition] = []
    flows: dict[str, str] = {}

    def _catalog() -> list[DeviceDefinition]:
        return list(paired_devices)

    def _list_opts() -> list[OnboardingOption]:
        return [
            OnboardingOption(
                handler="custom_ble_lamp",
                label="Custom BLE Lamp",
                description="Đèn BLE điều khiển trực tiếp qua host Bluetooth",
                transports=["bluetooth"],
            )
        ]

    def _start(req: OnboardingStartRequest) -> OnboardingStep:
        fid = "sdk_ble_flow_1"
        flows[fid] = str(req.discovery_data.get("name") or "BLE Lamp")
        return OnboardingStep(
            flow_id=fid,
            handler=req.handler,
            step_type="form",
            step_id="pair",
            title="Ghép nối đèn BLE",
            fields=[
                OnboardingField(name="pin", label="Mã ghép nối", field_type="password", required=True),
            ],
        )

    def _submit(flow_id: str, req: OnboardingSubmitRequest) -> OnboardingStep:
        if flow_id not in flows:
            raise OnboardingFlowNotFoundError(f"Unknown flow '{flow_id}'")
        if req.user_input.get("pin") != "super_secret_pin_987":
            return OnboardingStep(
                flow_id=flow_id,
                handler="custom_ble_lamp",
                step_type="form",
                step_id="pair",
                title="Ghép nối đèn BLE",
                fields=[
                    OnboardingField(name="pin", label="Mã ghép nối", field_type="password", required=True),
                ],
                errors={"pin": "invalid_pin"},
            )
        name = flows.pop(flow_id)
        paired_devices.append(
            DeviceDefinition(
                external_id="ble_desk_lamp",
                name=name,
                area="Bàn làm việc",
                control_type="toggle",
                risk_tier="low",
                state="off",
                attributes={"value": False},
            )
        )
        return OnboardingStep(
            flow_id=flow_id,
            handler="custom_ble_lamp",
            step_type="create_entry",
            title="Hoàn tất",
            entry_title=name,
            created_device_ids=["custom_ble:ble_desk_lamp"],
        )

    def _cancel(flow_id: str) -> bool:
        return flows.pop(flow_id, None) is not None

    ble_bridge = AegisDeviceBridge(
        bridge_id="custom_ble",
        display_name="Windows BLE Custom Bridge",
        bridge_token="tok_sdk_ble_e2e",
        base_url="http://custom-ble.local",
        catalog_provider=_catalog,
        discovery_hints=[
            DiscoveryHint(
                transport="bluetooth",
                handler="custom_ble_lamp",
                label="Custom BLE Lamp",
                ble_service_uuids=["0000ffe0-0000-1000-8000-00805f9b34fb"],
                ble_name_prefixes=["AegisBLE_"],
            )
        ],
        list_onboarding_options_handler=_list_opts,
        start_onboarding_handler=_start,
        submit_onboarding_handler=_submit,
        cancel_onboarding_handler=_cancel,
    )

    core_app = build_test_core_app(
        tmp_path,
        bridge_transport=httpx.ASGITransport(app=ble_bridge.app),
    )
    core_asgi_transport = httpx.ASGITransport(app=core_app)
    owner_hdr = {"Authorization": "Bearer tok_owner"}

    with TestClient(core_app) as client:
        assert client.portal is not None
        reg = client.portal.call(
            functools.partial(
                ble_bridge.register_with_core,
                owner_token="tok_owner",
                core_url="http://core.local",
                transport=core_asgi_transport,
            )
        )
        assert reg["bridge"]["supports_onboarding"] is True
        assert len(reg["bridge"]["discovery_hints"]) == 1

        # Match scanned BLE candidate against the SDK bridge's advertised discovery_hints
        matched = client.post(
            "/api/v1/devices/onboarding/match",
            headers=owner_hdr,
            json={
                "candidates": [
                    {
                        "candidate_id": "ble_1",
                        "transport": "bluetooth",
                        "name": "AegisBLE_DeskLamp",
                        "ble_service_uuids": ["ffe0"],
                    }
                ]
            },
        )
        assert matched.status_code == 200
        res = matched.json()["results"][0]
        assert res["matched"] is True
        assert res["bridge_id"] == "custom_ble"
        assert res["handler"] == "custom_ble_lamp"

        # Start & finish onboarding through Core -> SDK bridge -> auto-sync
        start_r = client.post(
            "/api/v1/devices/onboarding/bridges/custom_ble/flows",
            headers=owner_hdr,
            json={
                "handler": "custom_ble_lamp",
                "discovery_data": {"name": "Đèn bàn BLE"},
            },
        )
        assert start_r.status_code == 200
        fid = start_r.json()["step"]["flow_id"]

        done_r = client.post(
            f"/api/v1/devices/onboarding/bridges/custom_ble/flows/{fid}",
            headers=owner_hdr,
            json={"user_input": {"pin": "super_secret_pin_987"}},
        )
        assert done_r.status_code == 200
        assert done_r.json()["step"]["step_type"] == "create_entry"
        assert done_r.json()["synced_devices_count"] == 1

        connected = client.get("/api/v1/devices/connected", headers=owner_hdr).json()
        assert connected["can_onboard_devices"] is True
        assert [d["device_id"] for d in connected["devices"]] == ["custom_ble:ble_desk_lamp"]

        # Verify audit chain integrity and ensure submitted PIN secret is never written into receipts
        receipts_raw = (tmp_path / "data" / "audit_receipts.jsonl").read_text(encoding="utf-8")
        assert "super_secret_pin_987" not in receipts_raw
        assert client.get("/api/v1/audit/verify", headers=owner_hdr).json()["valid"] is True


def test_onboarding_flow_id_and_handler_reject_dot_traversal_segments() -> None:
    from app.bridges.store import validate_onboarding_flow_id, validate_onboarding_handler
    from bridges.sdk import validate_flow_id, validate_handler_id

    for bad_id in ("..", "..flow", "flow..1", ".hidden", "trailing.", "."):
        with pytest.raises(ValueError):
            validate_flow_id(bad_id)
        with pytest.raises(ValueError):
            validate_onboarding_flow_id(bad_id)
        with pytest.raises(ValueError):
            validate_handler_id(bad_id)
        with pytest.raises(ValueError):
            validate_onboarding_handler(bad_id)

    assert validate_flow_id("flow.1:abc_2-3") == "flow.1:abc_2-3"
    assert validate_onboarding_flow_id("flow.1:abc_2-3") == "flow.1:abc_2-3"
    assert validate_handler_id("homekit.v2_controller") == "homekit.v2_controller"
    assert validate_onboarding_handler("homekit.v2_controller") == "homekit.v2_controller"

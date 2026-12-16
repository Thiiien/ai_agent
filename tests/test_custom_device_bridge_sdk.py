from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bridges.sdk import (
    AegisDeviceBridge,
    BridgeActionError,
    DeviceDefinition,
    DeviceNotFoundError,
    DeviceState,
    ExecuteCommand,
)


def test_sdk_validates_device_schemas_redacts_secrets_and_authenticates_health_and_catalog() -> None:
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

    # Invalid external_id, control_type, risk_tier, slider bounds, and executable sensor fail fast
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

    # Register all 4 supported control types declaratively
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

    # Duplicate external_id is rejected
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
        }
        assert "br_tok_ultra_secret_901" not in health.text
        assert "wh_sec_ultra_secret_902" not in health.text

        # Hardware link offline state surfaces via /health cleanly
        bridge.set_online(False)
        offline_health = client.get("/health", headers=auth_hdr)
        assert offline_health.status_code == 503
        assert offline_health.json()["online"] is False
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
            attributes={"locked": True},
        ),
        execute=lambda act, _v: DeviceState(
            state="unlocked" if act == "turn_on" else "locked",
            attributes={"locked": act != "turn_on"},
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


@pytest.mark.asyncio
async def test_reference_custom_bridge_hardware_catalog_alerts_cli_and_zero_core_imports() -> None:
    import ast
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path
    import httpx

    from bridges.reference_custom_bridge import create_reference_custom_bridge

    webhook_calls: list[dict[str, object]] = []

    def _mock_core_webhook(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-bridge-webhook-secret") == "wh_ref_secret_321"
        body = json.loads(request.content.decode("utf-8"))
        webhook_calls.append(body)
        return httpx.Response(200, json={"status": "ok", "alert_id": f"alrt_{len(webhook_calls)}"})

    ref = create_reference_custom_bridge(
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

        r_vault = client.post(
            "/execute",
            headers=hdr,
            json={"external_id": "document_vault_lock", "action": "turn_on"},
        )
        assert r_vault.status_code == 200
        assert r_vault.json()["device"]["state"] == "unlocked"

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

    # Runnable CLI entrypoint: python -m bridges.reference_custom_bridge --print-catalog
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

    # Static zero-coupling architecture boundary check across ALL .py files in bridges/
    bridges_dir = repo_root / "bridges"
    py_files = sorted(bridges_dir.rglob("*.py"))
    assert len(py_files) >= 5
    forbidden_roots = {"app", "aegis_companion", "ui"}
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top not in forbidden_roots, f"Forbidden import '{alias.name}' in {py_file}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                assert top not in forbidden_roots, f"Forbidden import from '{node.module}' in {py_file}"


def test_end_to_end_reference_bridge_with_assistant_core_chat_approvals_and_companion_ws_alerts(
    tmp_path: Path,
) -> None:
    import functools
    import json
    import httpx
    from agent_framework.openai import OpenAIChatCompletionClient
    from openai import AsyncOpenAI

    from app.core.config import Settings
    from app.main import create_app
    from bridges.reference_custom_bridge import create_reference_custom_bridge

    async def _const_embed(texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in texts]

    ref_bridge = create_reference_custom_bridge(
        bridge_id="custom_workbench",
        display_name="Bàn Kỹ thuật Tự chế ESP32",
        bridge_token="br_e2e_workbench_tok_701",
        webhook_secret="wh_e2e_workbench_sec_702",
        base_url="http://custom-workbench.local:9110",
        core_url="http://aegis-core.local",
    )

    def _mock_ollama(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        messages = payload["messages"]
        last = messages[-1]
        role = last.get("role")
        last_text = str(last.get("content") or "")

        if role == "tool":
            trailing_tools: list[str] = []
            for m in reversed(messages):
                if m.get("role") == "tool":
                    trailing_tools.append(str(m.get("content") or ""))
                else:
                    break
            tool_blob = "\n".join(reversed(trailing_tools))
            if "415" in tool_blob:
                reply = "Nồng độ CO2 bàn kỹ thuật là 415 ppm và đèn bàn kỹ thuật đã được bật."
            else:
                reply = "Đã thực hiện thao tác trên thiết bị tự chế."
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-ref-tool",
                    "object": "chat.completion",
                    "created": 1700010001,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": reply},
                        }
                    ],
                },
            )

        if "CHẤP THUẬN" in last_text:
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-ref-appr",
                    "object": "chat.completion",
                    "created": 1700010002,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "Đã mở chốt khóa tủ tài liệu mật sau khi bạn phê duyệt.",
                            },
                        }
                    ],
                },
            )

        low_u = last_text.lower()
        if "co2" in low_u:
            tcalls = [
                {
                    "id": "call_ref_list",
                    "type": "function",
                    "function": {"name": "list_connected_devices", "arguments": "{}"},
                },
                {
                    "id": "call_ref_lamp",
                    "type": "function",
                    "function": {
                        "name": "control_connected_device",
                        "arguments": json.dumps(
                            {
                                "device_id": "custom_workbench:workbench_lamp",
                                "action": "turn_on",
                            }
                        ),
                    },
                },
            ]
        elif "tủ tài liệu" in low_u:
            tcalls = [
                {
                    "id": "call_ref_vault",
                    "type": "function",
                    "function": {
                        "name": "control_connected_device",
                        "arguments": json.dumps(
                            {
                                "device_id": "custom_workbench:document_vault_lock",
                                "action": "turn_on",
                            }
                        ),
                    },
                }
            ]
        else:
            tcalls = []

        return httpx.Response(
            200,
            json={
                "id": "cmpl-ref-req",
                "object": "chat.completion",
                "created": 1700010000,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {"role": "assistant", "content": None, "tool_calls": tcalls},
                    }
                ],
            },
        )

    maf_client = OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=AsyncOpenAI(
            api_key="local",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_ollama)),
            max_retries=0,
        ),
    )
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice,tok_bob:bob",
    )
    core_app = create_app(
        settings=settings,
        chat_client=maf_client,
        embed_fn=_const_embed,
        bridge_transport=httpx.ASGITransport(app=ref_bridge.app),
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

        # 7. Pair Companion Devices for Alice & Bob; emit hardware tamper & CO2 alerts live over WS!
        for hdr, did, name in (
            (alice_hdr, "phone_alice", "Alice Aegis Phone"),
            (bob_hdr, "phone_bob", "Bob Aegis Phone"),
        ):
            r_comp = client.post(
                "/api/v1/companion/devices/register",
                headers=hdr,
                json={
                    "device_id": did,
                    "device_name": name,
                    "platform": "android",
                    "capabilities": ["calendar.read"],
                },
            )
            assert r_comp.status_code == 200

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

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.security.receipts import list_recent_receipts, verify_receipt_chain
from bridges.home_assistant import HomeAssistantBridge
from tests._bridge_test_helpers import (
    LateBoundTransport,
    assert_zero_core_imports_in_bridges,
)
from tests.test_home_assistant_bridge import MockHomeAssistantServer


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.1, 0.2, 0.3] for _ in texts]


def test_proactive_settings_crud_owner_only_and_validation(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
    )
    app = create_app(settings=settings, embed_fn=_const_embed)
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}

    with TestClient(app) as client:
        # Unauthenticated -> 401
        assert client.get("/api/v1/voice-station/proactive-settings").status_code == 401
        assert (
            client.put(
                "/api/v1/voice-station/proactive-settings",
                json={"proactive_enabled": False},
            ).status_code
            == 401
        )

        # Non-Owner -> 403
        assert (
            client.get("/api/v1/voice-station/proactive-settings", headers=alice_hdr).status_code
            == 403
        )
        assert (
            client.put(
                "/api/v1/voice-station/proactive-settings",
                headers=alice_hdr,
                json={"proactive_enabled": False},
            ).status_code
            == 403
        )

        # Owner reads defaults
        res_default = client.get("/api/v1/voice-station/proactive-settings", headers=owner_hdr)
        assert res_default.status_code == 200
        defaults = res_default.json()
        assert defaults["proactive_enabled"] is True
        assert defaults["quiet_hours_start"] == "22:00"
        assert defaults["quiet_hours_end"] == "07:00"
        assert defaults["announcement_cooldown_seconds"] == 300
        assert defaults["arrival_trigger_device_ids"] == []
        assert defaults["person_user_mappings"] == {}
        assert defaults["allow_spoken_briefing_on_arrival"] == {}
        assert defaults["source"] == "default"

        # Validation rejects malformed Quiet Hours, negative cooldown, invalid user_id, and non-person.* mappings
        for bad_payload in (
            {"quiet_hours_start": "25:00"},
            {"quiet_hours_end": "7:5"},
            {"announcement_cooldown_seconds": -1},
            {"person_user_mappings": {"person.alice": "bad user!"}},
            {"allow_spoken_briefing_on_arrival": {"bad user!": True}},
        ):
            bad_res = client.put(
                "/api/v1/voice-station/proactive-settings",
                headers=owner_hdr,
                json=bad_payload,
            )
            assert bad_res.status_code in (400, 422), f"Expected failure for {bad_payload}"

        # Non-person.* mapping keys MUST be rejected with 422 to prevent privacy escalation
        for bad_mapping_key in (
            "binary_sensor.front_door",
            "ha:binary_sensor.front_door",
            "sensor.living_room_motion",
            "ha:sensor.temperature",
            "person.",
            ":person.alice",
        ):
            bad_map_res = client.put(
                "/api/v1/voice-station/proactive-settings",
                headers=owner_hdr,
                json={"person_user_mappings": {bad_mapping_key: "alice"}},
            )
            assert bad_map_res.status_code == 422, f"Expected 422 for non-person key {bad_mapping_key}"

        # Owner persists full configuration
        upd = client.put(
            "/api/v1/voice-station/proactive-settings",
            headers=owner_hdr,
            json={
                "proactive_enabled": True,
                "quiet_hours_start": "23:30",
                "quiet_hours_end": "06:45",
                "announcement_cooldown_seconds": 180,
                "arrival_trigger_device_ids": [
                    "ha:binary_sensor.front_door",
                    "ha:person.alice",
                    "ha:binary_sensor.front_door",
                ],
                "person_user_mappings": {
                    "ha:person.alice": "alice",
                    "person.owner": "owner",
                },
                "allow_spoken_briefing_on_arrival": {
                    "alice": True,
                    "owner": False,
                },
            },
        )
        assert upd.status_code == 200
        saved = upd.json()
        assert saved["proactive_enabled"] is True
        assert saved["quiet_hours_start"] == "23:30"
        assert saved["quiet_hours_end"] == "06:45"
        assert saved["announcement_cooldown_seconds"] == 180
        assert saved["arrival_trigger_device_ids"] == [
            "ha:binary_sensor.front_door",
            "ha:person.alice",
        ]
        assert saved["person_user_mappings"] == {
            "ha:person.alice": "alice",
            "person.owner": "owner",
        }
        assert saved["allow_spoken_briefing_on_arrival"] == {
            "alice": True,
            "owner": False,
        }
        assert saved["source"] == "database"
        assert saved["updated_at"]

    # Reload across fresh app instance
    app2 = create_app(settings=settings, embed_fn=_const_embed)
    with TestClient(app2) as client2:
        reloaded = client2.get("/api/v1/voice-station/proactive-settings", headers=owner_hdr)
        assert reloaded.status_code == 200
        assert reloaded.json()["quiet_hours_start"] == "23:30"
        assert reloaded.json()["person_user_mappings"]["ha:person.alice"] == "alice"
        assert reloaded.json()["allow_spoken_briefing_on_arrival"]["alice"] is True

    # Immutable owner.admin.v1 receipt recorded and chain valid
    receipts = list_recent_receipts(data_dir / "audit_receipts.jsonl", limit=20)
    assert any(
        r.get("type") == "owner.admin.v1"
        and r.get("tool_name") == "update_proactive_announcement_settings"
        for r in receipts
    )
    assert verify_receipt_chain(data_dir / "audit_receipts.jsonl")["valid"] is True


def test_ha_bridge_person_domain_and_webhook_alert_frame_preserves_transition_metadata(
    tmp_path: Path,
) -> None:
    assert_zero_core_imports_in_bridges(Path(__file__).resolve().parent.parent)

    ha_server = MockHomeAssistantServer(
        expected_token="ha_llat_proactive_test_123",
        entities=[
            {
                "entity_id": "person.alice",
                "state": "not_home",
                "attributes": {"friendly_name": "Alice", "area_name": "Lối vào"},
            },
            {
                "entity_id": "binary_sensor.front_door",
                "state": "off",
                "attributes": {
                    "friendly_name": "Cảm biến cửa chính",
                    "area_name": "Phòng khách",
                    "device_class": "door",
                },
            },
        ],
    )
    core_transport = LateBoundTransport()
    bridge = HomeAssistantBridge(
        bridge_id="home_assistant",
        display_name="Home Assistant",
        base_url="http://ha-bridge.local:9120",
        bridge_token="br_tok_proactive_123456",
        webhook_secret="wh_sec_proactive_123456",
        ha_url="http://ha.local:8123",
        ha_token="ha_llat_proactive_test_123",
        ha_event_secret="ev_sec_proactive_123456",
        core_url="http://testserver",
        ha_transport=ha_server.transport(),
        core_transport=core_transport,
    )

    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
    )
    bridge_transport = httpx.ASGITransport(app=bridge.app)
    app = create_app(
        settings=settings,
        embed_fn=_const_embed,
        bridge_transport=bridge_transport,
    )
    core_transport.target = httpx.ASGITransport(app=app)

    observed_frames: list[dict[str, Any]] = []

    async def _capture_listener(frame: dict[str, Any], recipients: set[str]) -> None:
        observed_frames.append(dict(frame))

    app.state.bridge_alert_listeners.append(_capture_listener)
    owner_hdr = {"Authorization": "Bearer tok_owner"}

    with TestClient(app) as core_client, TestClient(bridge.app) as ha_client:
        # HA bridge discovers person.alice cleanly when person domain is enabled
        cat = ha_client.get(
            "/devices",
            headers={"Authorization": "Bearer br_tok_proactive_123456"},
        )
        assert cat.status_code == 200
        by_ext = {d["external_id"]: d for d in cat.json()["devices"]}
        assert "person.alice" in by_ext
        assert by_ext["person.alice"]["control_type"] == "sensor"
        assert by_ext["person.alice"]["risk_tier"] == "low"
        assert by_ext["person.alice"]["state"] == "not_home"

        # Register HA bridge in Assistant Core and sync devices
        reg = core_client.post(
            "/api/v1/owner/bridges",
            headers=owner_hdr,
            json={
                "bridge_id": "home_assistant",
                "display_name": "Home Assistant",
                "base_url": "http://ha-bridge.local:9120",
                "bridge_token": "br_tok_proactive_123456",
                "webhook_secret": "wh_sec_proactive_123456",
            },
        )
        assert reg.status_code in (200, 201)

        # Forward person arrival transition through /ha/events -> Assistant Core webhook
        ev = ha_client.post(
            "/ha/events",
            headers={"X-HA-Event-Secret": "ev_sec_proactive_123456"},
            json={
                "entity_id": "person.alice",
                "friendly_name": "Alice",
                "previous_state": "not_home",
                "state": "home",
                "area": "Lối vào",
                "attributes": {"source": "device_tracker.alice_phone"},
            },
        )
        assert ev.status_code == 200
        assert len(observed_frames) == 1
        frame = observed_frames[0]
        assert frame["device_id"] == "home_assistant:person.alice"
        assert frame["state"] == "home"
        assert frame["previous_state"] == "not_home"
        assert frame["area"] == "Lối vào"
        assert frame["attributes"]["previous_state"] == "not_home"
        assert frame["attributes"]["source"] == "device_tracker.alice_phone"


def _register_test_bridge(client: TestClient, owner_hdr: dict[str, str], bridge_id: str = "ha") -> str:
    wh_secret = "wh_proactive_secret_987654"
    reg = client.post(
        "/api/v1/owner/bridges",
        headers=owner_hdr,
        json={
            "bridge_id": bridge_id,
            "display_name": "Home Assistant",
            "base_url": "http://ha-bridge.local:9120",
            "bridge_token": "br_tok_proactive_987654",
            "webhook_secret": wh_secret,
        },
    )
    assert reg.status_code in (200, 201), reg.text
    return wh_secret


def _post_webhook(
    client: TestClient,
    bridge_id: str,
    wh_secret: str,
    *,
    device_id: str,
    state: str,
    previous_state: str | None = None,
    area: str = "Phòng khách",
    title: str = "Presence event",
    message: str = "State changed",
    extra_attrs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    attrs: dict[str, Any] = {"area": area}
    if previous_state is not None:
        attrs["previous_state"] = previous_state
    if extra_attrs:
        attrs.update(extra_attrs)
    resp = client.post(
        f"/api/v1/bridges/{bridge_id}/webhook",
        headers={"X-Bridge-Webhook-Secret": wh_secret},
        json={
            "device_id": device_id,
            "severity": "info",
            "title": title,
            "message": message,
            "state": state,
            "attributes": attrs,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_proactive_engine_arrival_non_arrival_disabled_and_zero_llm_calls(
    tmp_path: Path,
) -> None:
    llm_calls = 0

    class _ExplodingChatClient:
        async def get_response(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal llm_calls
            llm_calls += 1
            raise AssertionError("Proactive deterministic engine must run without calling LLM")

    now_holder = {"dt": datetime(2026, 12, 17, 18, 30, 0, tzinfo=timezone.utc)}
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
        VOICE_STATION_TOKEN="vs_tok_proactive_123456",
    )
    app = create_app(
        settings=settings,
        chat_client=_ExplodingChatClient(),
        embed_fn=_const_embed,
        proactive_clock=lambda: now_holder["dt"],
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    station_hdr = {"X-Voice-Station-Token": "vs_tok_proactive_123456"}

    with TestClient(app) as client:
        wh_secret = _register_test_bridge(client, owner_hdr, bridge_id="ha")
        # Register voice station
        hb = client.post(
            "/api/v1/voice-station/heartbeat",
            headers=station_hdr,
            json={"station_id": "living_room", "room_area": "Phòng khách"},
        )
        assert hb.status_code == 200

        # Configure arrival triggers with cooldown=0 to test transition logic cleanly
        cfg = client.put(
            "/api/v1/voice-station/proactive-settings",
            headers=owner_hdr,
            json={
                "proactive_enabled": True,
                "quiet_hours_start": "22:00",
                "quiet_hours_end": "07:00",
                "announcement_cooldown_seconds": 0,
                "arrival_trigger_device_ids": [
                    "ha:binary_sensor.front_door",
                    "ha:person.alice",
                ],
            },
        )
        assert cfg.status_code == 200

        # 1. Unconfigured device -> ignored silently (no playback, no proactive receipt)
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="binary_sensor.kitchen_window",
            state="on",
            previous_state="off",
        )
        polled = client.get("/api/v1/voice-station/stations/living_room/playback", headers=station_hdr)
        assert polled.json()["items"] == []

        # 2. Non-arrival transitions -> suppressed_non_arrival (departure & duplicate state)
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="person.alice",
            state="not_home",
            previous_state="home",
        )
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="person.alice",
            state="home",
            previous_state="home",
        )
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="binary_sensor.front_door",
            state="off",
            previous_state="on",
        )
        polled = client.get("/api/v1/voice-station/stations/living_room/playback", headers=station_hdr)
        assert polled.json()["items"] == []

        # 3. Genuine arrival transition (closed -> open) -> enqueued with short TTL + spoken receipt
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="binary_sensor.front_door",
            state="open",
            previous_state="closed",
        )
        polled = client.get("/api/v1/voice-station/stations/living_room/playback", headers=station_hdr)
        items = polled.json()["items"]
        assert len(items) == 1
        assert items[0]["kind"] == "proactive_announcement"
        assert items[0]["privacy_scope"] == "shared_room"
        assert items[0]["ttl_seconds"] <= 120.0
        assert items[0]["text"].strip() != ""
        # Ack item
        client.post(
            f"/api/v1/voice-station/stations/living_room/playback/{items[0]['item_id']}/ack",
            headers=station_hdr,
            json={"status": "played"},
        )

        # 4. Disable proactive announcements -> genuine arrival suppressed_disabled
        client.put(
            "/api/v1/voice-station/proactive-settings",
            headers=owner_hdr,
            json={"proactive_enabled": False},
        )
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="person.alice",
            state="home",
            previous_state="not_home",
        )
        polled = client.get("/api/v1/voice-station/stations/living_room/playback", headers=station_hdr)
        assert polled.json()["items"] == []

    assert llm_calls == 0

    receipts = [
        r
        for r in list_recent_receipts(data_dir / "audit_receipts.jsonl", limit=50)
        if r.get("tool_name") == "proactive_announcement"
    ]
    outcomes = [r["outcome"] for r in receipts]
    assert outcomes.count("suppressed_non_arrival") == 3
    assert outcomes.count("spoken") == 1
    assert outcomes.count("suppressed_disabled") == 1
    for r in receipts:
        assert r["metadata"]["trigger_device_id"] in (
            "ha:binary_sensor.front_door",
            "ha:person.alice",
        )
        assert r["metadata"]["privacy_scope"] == "shared_room"
    assert verify_receipt_chain(data_dir / "audit_receipts.jsonl")["valid"] is True


def test_proactive_engine_quiet_hours_crossing_midnight_and_cooldown_window(
    tmp_path: Path,
) -> None:
    now_holder = {"dt": datetime(2026, 12, 17, 23, 30, 0, tzinfo=timezone.utc)}
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="vs_tok_qh_123456",
    )
    app = create_app(
        settings=settings,
        embed_fn=_const_embed,
        proactive_clock=lambda: now_holder["dt"],
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    station_hdr = {"X-Voice-Station-Token": "vs_tok_qh_123456"}

    with TestClient(app) as client:
        wh_secret = _register_test_bridge(client, owner_hdr, bridge_id="ha")
        client.post(
            "/api/v1/voice-station/heartbeat",
            headers=station_hdr,
            json={"station_id": "living_room", "room_area": "Phòng khách"},
        )
        client.put(
            "/api/v1/voice-station/proactive-settings",
            headers=owner_hdr,
            json={
                "proactive_enabled": True,
                "quiet_hours_start": "22:00",
                "quiet_hours_end": "07:00",
                "announcement_cooldown_seconds": 300,
                "arrival_trigger_device_ids": [
                    "ha:binary_sensor.front_door",
                    "ha:binary_sensor.entry_motion",
                ],
            },
        )

        # 23:30 (before midnight inside 22:00..07:00) -> suppressed_quiet_hours
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="binary_sensor.front_door",
            state="on",
            previous_state="off",
        )
        # 02:15 (after midnight inside 22:00..07:00) -> suppressed_quiet_hours
        now_holder["dt"] = datetime(2026, 12, 18, 2, 15, 0, tzinfo=timezone.utc)
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="binary_sensor.front_door",
            state="on",
            previous_state="off",
        )
        polled = client.get("/api/v1/voice-station/stations/living_room/playback", headers=station_hdr)
        assert polled.json()["items"] == []

        # 07:00 (exact end boundary of [22:00, 07:00)) -> spoken!
        now_holder["dt"] = datetime(2026, 12, 18, 7, 0, 0, tzinfo=timezone.utc)
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="binary_sensor.front_door",
            state="on",
            previous_state="off",
        )
        polled = client.get("/api/v1/voice-station/stations/living_room/playback", headers=station_hdr)
        assert len(polled.json()["items"]) == 1
        item_id_1 = polled.json()["items"][0]["item_id"]
        client.post(
            f"/api/v1/voice-station/stations/living_room/playback/{item_id_1}/ack",
            headers=station_hdr,
            json={"status": "played"},
        )

        # 07:02 (120s < 300s cooldown) -> second entryway sensor suppressed_cooldown
        now_holder["dt"] = datetime(2026, 12, 18, 7, 2, 0, tzinfo=timezone.utc)
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="binary_sensor.entry_motion",
            state="on",
            previous_state="off",
        )
        polled = client.get("/api/v1/voice-station/stations/living_room/playback", headers=station_hdr)
        assert polled.json()["items"] == []

        # 07:05:05 (305s >= 300s cooldown) -> spoken again!
        now_holder["dt"] = datetime(2026, 12, 18, 7, 5, 5, tzinfo=timezone.utc)
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="binary_sensor.front_door",
            state="on",
            previous_state="off",
        )
        polled = client.get("/api/v1/voice-station/stations/living_room/playback", headers=station_hdr)
        assert len(polled.json()["items"]) == 1

    receipts = [
        r
        for r in list_recent_receipts(data_dir / "audit_receipts.jsonl", limit=50)
        if r.get("tool_name") == "proactive_announcement"
    ]
    outcomes = [r["outcome"] for r in receipts]
    assert outcomes.count("suppressed_quiet_hours") == 2
    assert outcomes.count("suppressed_cooldown") == 1
    assert outcomes.count("spoken") == 2
    assert verify_receipt_chain(data_dir / "audit_receipts.jsonl")["valid"] is True


def test_proactive_privacy_boundary_shared_room_vs_opted_in_person_briefing(
    tmp_path: Path,
) -> None:
    now_holder = {"dt": datetime(2026, 12, 17, 17, 30, 0, tzinfo=timezone.utc)}
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    sandbox_dir.mkdir(parents=True, exist_ok=True)
    # Private sandbox file that must NEVER appear in any proactive announcement
    (sandbox_dir / "alice").mkdir(parents=True, exist_ok=True)
    (sandbox_dir / "alice" / "diary.txt").write_text("TOP_SECRET_SANDBOX_NOTE", encoding="utf-8")

    ha_server = MockHomeAssistantServer(
        expected_token="ha_llat_privacy_test_123",
        entities=[
            {
                "entity_id": "sensor.living_room_temperature",
                "state": "26.5",
                "attributes": {
                    "friendly_name": "Nhiệt độ phòng khách",
                    "area_name": "Phòng khách",
                    "device_class": "temperature",
                    "unit_of_measurement": "°C",
                },
            },
            {
                "entity_id": "binary_sensor.front_door",
                "state": "off",
                "attributes": {
                    "friendly_name": "Cửa chính",
                    "area_name": "Phòng khách",
                    "device_class": "door",
                },
            },
            {
                "entity_id": "person.alice",
                "state": "not_home",
                "attributes": {"friendly_name": "Alice"},
            },
            {
                "entity_id": "person.bob",
                "state": "not_home",
                "attributes": {"friendly_name": "Bob"},
            },
        ],
    )
    core_transport = LateBoundTransport()
    bridge = HomeAssistantBridge(
        bridge_id="ha",
        display_name="Home Assistant",
        base_url="http://ha-bridge.local:9120",
        bridge_token="br_tok_priv_123456",
        webhook_secret="wh_sec_priv_123456",
        ha_url="http://ha.local:8123",
        ha_token="ha_llat_privacy_test_123",
        ha_event_secret="ev_sec_priv_123456",
        include_domains=["person"],
        core_url="http://testserver",
        ha_transport=ha_server.transport(),
        core_transport=core_transport,
    )
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
        API_TOKENS="tok_owner:owner,tok_alice:alice,tok_bob:bob",
        VOICE_STATION_TOKEN="vs_tok_priv_123456",
    )
    app = create_app(
        settings=settings,
        embed_fn=_const_embed,
        bridge_transport=httpx.ASGITransport(app=bridge.app),
        proactive_clock=lambda: now_holder["dt"],
    )
    core_transport.target = httpx.ASGITransport(app=app)
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}
    bob_hdr = {"Authorization": "Bearer tok_bob"}
    station_hdr = {"X-Voice-Station-Token": "vs_tok_priv_123456"}

    with TestClient(app) as client:
        # Register bridge & expose living room temperature sensor to shared_room
        reg = client.post(
            "/api/v1/owner/bridges",
            headers=owner_hdr,
            json={
                "bridge_id": "ha",
                "display_name": "Home Assistant",
                "base_url": "http://ha-bridge.local:9120",
                "bridge_token": "br_tok_priv_123456",
                "webhook_secret": "wh_sec_priv_123456",
            },
        )
        assert reg.status_code in (200, 201)
        sync_res = client.post("/api/v1/owner/bridges/ha/sync", headers=owner_hdr)
        assert sync_res.status_code == 200
        pol = client.put(
            "/api/v1/owner/bridges/access-policy/shared_room",
            headers=owner_hdr,
            json={"device_ids": ["ha:sensor.living_room_temperature"]},
        )
        assert pol.status_code == 200

        # Seed private tasks for Alice (one safe, one with secret password!) and Bob, plus private memory
        assert (
            client.post(
                "/api/v1/tasks",
                headers=alice_hdr,
                json={"title": "Mua sữa tươi cho bữa tối"},
            ).status_code
            in (200, 201)
        )
        assert (
            client.post(
                "/api/v1/tasks",
                headers=alice_hdr,
                json={"title": "Đổi mật khẩu ngân hàng OTP 991234"},
            ).status_code
            in (200, 201)
        )
        assert (
            client.post(
                "/api/v1/tasks",
                headers=bob_hdr,
                json={"title": "BOB_PRIVATE_TASK_XYZ"},
            ).status_code
            in (200, 201)
        )
        assert (
            client.post(
                "/api/v1/memory",
                headers=alice_hdr,
                json={
                    "category": "fact",
                    "fact": "ALICE_PRIVATE_MEMORY_SECRET",
                },
            ).status_code
            in (200, 201)
        )

        client.post(
            "/api/v1/voice-station/heartbeat",
            headers=station_hdr,
            json={"station_id": "living_room", "room_area": "Phòng khách"},
        )

        # Configure triggers: door + person.alice + person.bob; Alice opted IN, Bob NOT opted in (default False)
        client.put(
            "/api/v1/voice-station/proactive-settings",
            headers=owner_hdr,
            json={
                "proactive_enabled": True,
                "announcement_cooldown_seconds": 0,
                "arrival_trigger_device_ids": [
                    "ha:binary_sensor.front_door",
                    "ha:person.alice",
                    "ha:person.bob",
                ],
                "person_user_mappings": {
                    "ha:person.alice": "alice",
                    "ha:person.bob": "bob",
                },
                "allow_spoken_briefing_on_arrival": {
                    "alice": True,
                    # bob omitted -> defaults to False!
                },
            },
        )

        # 1. Generic front door sensor -> strictly shared_room (indoor temp ok, NO private tasks/memory/sandbox)
        _post_webhook(
            client,
            "ha",
            "wh_sec_priv_123456",
            device_id="binary_sensor.front_door",
            state="on",
            previous_state="off",
        )
        items_door = client.get(
            "/api/v1/voice-station/stations/living_room/playback",
            headers=station_hdr,
        ).json()["items"]
        assert len(items_door) == 1
        door_item = items_door[0]
        assert door_item["privacy_scope"] == "shared_room"
        assert "26.5°C" in door_item["text"]
        assert "Mua sữa" not in door_item["text"]
        assert "BOB_PRIVATE_TASK_XYZ" not in door_item["text"]
        assert "ALICE_PRIVATE_MEMORY_SECRET" not in door_item["text"]
        assert "TOP_SECRET_SANDBOX_NOTE" not in door_item["text"]
        client.post(
            f"/api/v1/voice-station/stations/living_room/playback/{door_item['item_id']}/ack",
            headers=station_hdr,
            json={"status": "played"},
        )

        # 2. Mapped person.bob with opt-in disabled (default False) -> stays shared_room, NO Bob tasks!
        _post_webhook(
            client,
            "ha",
            "wh_sec_priv_123456",
            device_id="person.bob",
            state="home",
            previous_state="not_home",
        )
        items_bob = client.get(
            "/api/v1/voice-station/stations/living_room/playback",
            headers=station_hdr,
        ).json()["items"]
        assert len(items_bob) == 1
        bob_item = items_bob[0]
        assert bob_item["privacy_scope"] == "shared_room"
        assert "BOB_PRIVATE_TASK_XYZ" not in bob_item["text"]
        assert "Mua sữa" not in bob_item["text"]
        client.post(
            f"/api/v1/voice-station/stations/living_room/playback/{bob_item['item_id']}/ack",
            headers=station_hdr,
            json={"status": "played"},
        )

        # 3. Mapped person.alice with allow_spoken_briefing_on_arrival["alice"]=True -> user_opted_in!
        # Includes Alice's non-sensitive task, filters out password/OTP task, never leaks Bob or Memory/Sandbox!
        _post_webhook(
            client,
            "ha",
            "wh_sec_priv_123456",
            device_id="person.alice",
            state="home",
            previous_state="not_home",
        )
        items_alice = client.get(
            "/api/v1/voice-station/stations/living_room/playback",
            headers=station_hdr,
        ).json()["items"]
        assert len(items_alice) == 1
        alice_item = items_alice[0]
        assert alice_item["privacy_scope"] == "user_opted_in"
        assert "Mua sữa tươi cho bữa tối" in alice_item["text"]
        assert "991234" not in alice_item["text"]
        assert "mật khẩu" not in alice_item["text"].lower()
        assert "BOB_PRIVATE_TASK_XYZ" not in alice_item["text"]
        assert "ALICE_PRIVATE_MEMORY_SECRET" not in alice_item["text"]
        assert "TOP_SECRET_SANDBOX_NOTE" not in alice_item["text"]

    receipts = [
        r
        for r in list_recent_receipts(data_dir / "audit_receipts.jsonl", limit=30)
        if r.get("tool_name") == "proactive_announcement"
    ]
    scopes = [r["metadata"]["privacy_scope"] for r in receipts]
    assert scopes.count("shared_room") == 2
    assert scopes.count("user_opted_in") == 1
    assert verify_receipt_chain(data_dir / "audit_receipts.jsonl")["valid"] is True


def test_owner_test_announcement_endpoint_authorization_preview_and_queue(
    tmp_path: Path,
) -> None:
    # Set clock inside Quiet Hours (23:15) to prove immediate preview works by default
    now_holder = {"dt": datetime(2026, 12, 17, 23, 15, 0, tzinfo=timezone.utc)}
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
        VOICE_STATION_TOKEN="vs_tok_ta_123456",
    )
    app = create_app(
        settings=settings,
        embed_fn=_const_embed,
        proactive_clock=lambda: now_holder["dt"],
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}
    station_hdr = {"X-Voice-Station-Token": "vs_tok_ta_123456"}

    with TestClient(app) as client:
        # 401 unauthenticated, 403 non-Owner
        assert client.post("/api/v1/voice-station/test-announcement", json={}).status_code == 401
        assert (
            client.post(
                "/api/v1/voice-station/test-announcement",
                headers=alice_hdr,
                json={},
            ).status_code
            == 403
        )

        # Register station, create Alice task, and configure person mapping + opt-in
        client.post(
            "/api/v1/voice-station/heartbeat",
            headers=station_hdr,
            json={"station_id": "living_room", "room_area": "Phòng khách"},
        )
        client.post(
            "/api/v1/tasks",
            headers=alice_hdr,
            json={"title": "Kiểm tra lịch họp sáng mai"},
        )
        client.put(
            "/api/v1/voice-station/proactive-settings",
            headers=owner_hdr,
            json={
                "proactive_enabled": True,
                "quiet_hours_start": "22:00",
                "quiet_hours_end": "07:00",
                "arrival_trigger_device_ids": [
                    "ha:binary_sensor.front_door",
                    "ha:person.alice",
                ],
                "person_user_mappings": {"ha:person.alice": "alice"},
                "allow_spoken_briefing_on_arrival": {"alice": True},
            },
        )

        # 1. Generic arrival preview enqueues immediately even during Quiet Hours (shared_room only)
        res_shared = client.post(
            "/api/v1/voice-station/test-announcement",
            headers=owner_hdr,
            json={"device_id": "ha:binary_sensor.front_door"},
        )
        assert res_shared.status_code == 200
        body_shared = res_shared.json()
        assert body_shared["status"] == "queued"
        assert body_shared["outcome"] == "spoken"
        assert body_shared["privacy_scope"] == "shared_room"
        assert body_shared["item"]["kind"] == "proactive_announcement"
        assert body_shared["text"] == body_shared["item"]["text"]
        assert "lịch họp" not in body_shared["text"]
        assert isinstance(body_shared["receipt_seq"], int)

        # 2. Mapped opted-in person arrival preview includes non-sensitive briefing
        res_person = client.post(
            "/api/v1/voice-station/test-announcement",
            headers=owner_hdr,
            json={"device_id": "ha:person.alice"},
        )
        assert res_person.status_code == 200
        body_person = res_person.json()
        assert body_person["status"] == "queued"
        assert body_person["privacy_scope"] == "user_opted_in"
        assert body_person["target_user_id"] == "alice"
        assert "Kiểm tra lịch họp sáng mai" in body_person["text"]

        # 3. With respect_rules=True during Quiet Hours -> suppressed_quiet_hours
        res_quiet = client.post(
            "/api/v1/voice-station/test-announcement",
            headers=owner_hdr,
            json={"device_id": "ha:binary_sensor.front_door", "respect_rules": True},
        )
        assert res_quiet.status_code == 200
        body_quiet = res_quiet.json()
        assert body_quiet["status"] == "suppressed"
        assert body_quiet["outcome"] == "suppressed_quiet_hours"
        assert body_quiet["item"] is None

        # Verify both queued test announcements are present in the station playback queue
        polled = client.get(
            "/api/v1/voice-station/stations/living_room/playback",
            headers=station_hdr,
        )
        assert len(polled.json()["items"]) == 2

    assert verify_receipt_chain(data_dir / "audit_receipts.jsonl")["valid"] is True


def test_proactive_runtime_ignores_non_person_mapping_and_keeps_shared_room_privacy(
    tmp_path: Path,
) -> None:
    import json

    from app.memory.db import connect_db
    from app.voice_station.proactive import (
        PROACTIVE_ANNOUNCEMENT_SETTINGS_KEY,
        _resolve_mapped_user_id,
    )

    # Unit defense-in-depth check on resolver
    assert _resolve_mapped_user_id("ha:binary_sensor.front_door", {"ha:binary_sensor.front_door": "alice"}) is None
    assert _resolve_mapped_user_id("binary_sensor.front_door", {"binary_sensor.front_door": "alice"}) is None
    assert _resolve_mapped_user_id("ha:person.alice", {"ha:person.alice": "alice"}) == "alice"

    now_holder = {"dt": datetime(2026, 12, 17, 17, 30, 0, tzinfo=timezone.utc)}
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
        VOICE_STATION_TOKEN="vs_tok_iso_123456",
    )
    app = create_app(
        settings=settings,
        embed_fn=_const_embed,
        proactive_clock=lambda: now_holder["dt"],
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}
    station_hdr = {"X-Voice-Station-Token": "vs_tok_iso_123456"}

    with TestClient(app) as client:
        wh_secret = _register_test_bridge(client, owner_hdr, bridge_id="ha")
        client.post(
            "/api/v1/voice-station/heartbeat",
            headers=station_hdr,
            json={"station_id": "living_room", "room_area": "Phòng khách"},
        )
        assert (
            client.post(
                "/api/v1/tasks",
                headers=alice_hdr,
                json={"title": "ALICE_PRIVATE_TASK_NEVER_SPEAK_ON_DOOR"},
            ).status_code
            in (200, 201)
        )
        # Save valid settings first, then tamper SQLite directly with a non-person.* mapping
        assert (
            client.put(
                "/api/v1/voice-station/proactive-settings",
                headers=owner_hdr,
                json={
                    "proactive_enabled": True,
                    "announcement_cooldown_seconds": 0,
                    "arrival_trigger_device_ids": ["ha:binary_sensor.front_door"],
                    "allow_spoken_briefing_on_arrival": {"alice": True},
                },
            ).status_code
            == 200
        )
        tampered = json.dumps(
            {
                "proactive_enabled": True,
                "quiet_hours_start": "22:00",
                "quiet_hours_end": "07:00",
                "announcement_cooldown_seconds": 0,
                "arrival_trigger_device_ids": ["ha:binary_sensor.front_door"],
                "person_user_mappings": {"ha:binary_sensor.front_door": "alice"},
                "allow_spoken_briefing_on_arrival": {"alice": True},
            }
        )
        with connect_db(data_dir / "ai_agent.db") as conn:
            conn.execute(
                "UPDATE system_settings SET value_json = ? WHERE key = ?",
                (tampered, PROACTIVE_ANNOUNCEMENT_SETTINGS_KEY),
            )
            conn.commit()

        # Door sensor opens -> MUST stay strictly shared_room and NEVER speak Alice's private task!
        _post_webhook(
            client,
            "ha",
            wh_secret,
            device_id="binary_sensor.front_door",
            state="on",
            previous_state="off",
        )
        items = client.get(
            "/api/v1/voice-station/stations/living_room/playback",
            headers=station_hdr,
        ).json()["items"]
        assert len(items) == 1
        assert items[0]["privacy_scope"] == "shared_room"
        assert "ALICE_PRIVATE_TASK_NEVER_SPEAK_ON_DOOR" not in items[0]["text"]

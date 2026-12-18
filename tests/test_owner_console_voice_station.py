from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import chromadb
import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.2, 0.4, 0.6] for _ in texts]


def _build_stub_chat_client() -> OpenAIChatCompletionClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(
            200,
            json={
                "id": "c-vs-ui",
                "object": "chat.completion",
                "created": 1700000600,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "Chào mừng về nhà! Phòng khách đang sẵn sàng.",
                        },
                    }
                ],
            },
        )

    oa = AsyncOpenAI(
        base_url="http://localhost:11434/v1",
        api_key="local",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )
    return OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa)


def _create_test_app(tmp_path: Path) -> Any:
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    uploads_dir = data_dir / "knowledge_uploads"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
        ALLOWED_INGEST_DIRS=str(uploads_dir),
    )
    chroma_client = chromadb.EphemeralClient()
    return create_app(
        settings=settings,
        chat_client=_build_stub_chat_client(),
        chroma_client=chroma_client,
        embed_fn=_const_embed,
    )


def test_owner_console_serves_home_node_voice_station_ui_contract(tmp_path: Path) -> None:
    app = _create_test_app(tmp_path)

    with TestClient(app) as client:
        html = client.get("/ui/").text
        js = client.get("/ui/app.js").text
        css_resp = client.get("/ui/styles.css")
        assert css_resp.status_code == 200

        # 1. Navigation tab and panel exist
        assert 'data-tab="voice"' in html
        assert "Home Node &amp; Voice Station" in html or "Home Node & Voice Station" in html
        assert 'id="tab-voice"' in html

        # 2. Live station status section & refresh button
        assert 'id="vs-stations-list"' in html
        assert 'id="vs-refresh-btn"' in html
        assert 'id="vs-test-mic-form"' in html
        assert 'id="vs-test-mic-btn"' in html
        assert 'id="vs-test-mic-result"' in html
        assert "/api/v1/voice-station/test-mic" in js

        # 3. Voice Station settings form controls & online-TTS privacy note
        for control_id in (
            "vs-settings-form",
            "vs-enabled",
            "vs-wake-name",
            "vs-wake-aliases",
            "vs-language",
            "vs-stt-model",
            "vs-tts-engine",
            "vs-edge-tts-privacy-note",
            "vs-tts-voice",
            "vs-input-device",
            "vs-output-device",
            "vs-vad-threshold",
            "vs-barge-in-enabled",
        ):
            assert f'id="{control_id}"' in html, f"Missing HTML control: {control_id}"
        assert 'value="piper"' in html
        assert 'value="edge_tts"' in html
        for stt_opt in ("sherpa-vi", "small", "base", "tiny"):
            assert f'value="{stt_opt}"' in html, f"Missing stt_model option: {stt_opt}"
        assert "Sherpa-ONNX Zipformer-vi-30M" in html
        assert "faster-whisper small" in html

        # 4. Proactive Announcement settings controls & privacy opt-in container
        for control_id in (
            "vs-proactive-form",
            "vs-proactive-enabled",
            "vs-quiet-start",
            "vs-quiet-end",
            "vs-cooldown-seconds",
            "vs-trigger-devices-list",
            "vs-trigger-devices-manual",
            "vs-person-mappings-list",
            "vs-add-person-mapping-btn",
            "vs-briefing-optin-list",
        ):
            assert f'id="{control_id}"' in html, f"Missing HTML control: {control_id}"
        assert "allow_spoken_briefing_on_arrival" in html

        # 5. One-click live test actions (Test Voice & Test Arrival Announcement)
        for control_id in (
            "vs-test-speak-form",
            "vs-test-speak-station",
            "vs-test-speak-text",
            "vs-test-speak-result",
            "vs-test-announcement-form",
            "vs-test-ann-device",
            "vs-test-ann-user",
            "vs-test-ann-station",
            "vs-test-ann-respect-rules",
            "vs-test-announcement-result",
        ):
            assert f'id="{control_id}"' in html, f"Missing HTML control: {control_id}"

        # 6. JS wires all Voice Station & Proactive Announcement API endpoints and shared_room bridge policy target
        for endpoint in (
            "/api/v1/voice-station/stations",
            "/api/v1/voice-station/settings",
            "/api/v1/voice-station/proactive-settings",
            "/api/v1/voice-station/test-speak",
            "/api/v1/voice-station/test-announcement",
        ):
            assert endpoint in js, f"Missing API binding in ui/app.js: {endpoint}"
        assert "shared_room" in js
        assert "Voice Station — Không gian chung" in js

        # 6b. Live Monitor auto-refresh (1.5s, visibility-aware, non-overlapping), Vietnamese phase badges, and "Vừa nghe thấy" box
        assert "visibilitychange" in js
        assert "visibilityState" in js
        assert "1500" in js
        for vi_label in (
            "Đang trực mic",
            "Đang chờ câu lệnh",
            "Đang chờ Assistant phản hồi...",
            "Đang phát loa",
            "Đang tắt mic",
            "Thiếu thiết bị âm thanh",
            "Vừa nghe thấy",
            "Khớp tên đánh thức",
            "Chưa khớp tên đánh thức",
        ):
            assert vi_label in js, f"Missing live monitor Vietnamese label in ui/app.js: {vi_label}"
        for field_name in (
            "last_heard_text",
            "last_wake_matched",
            "last_reply_preview",
            "last_heard_at",
        ):
            assert field_name in js, f"Missing live monitor field binding in ui/app.js: {field_name}"
        assert re.search(r"escapeHtml\(\s*st\.last_heard_text\s*\)", js)
        assert re.search(r"escapeHtml\(\s*st\.last_reply_preview\s*\)", js)
        assert ".station-heard-box" in css_resp.text

        # 7. Extract only the new #tab-voice HTML slice and verify zero glossary _Avoid_ terms
        m = re.search(r'<section id="tab-voice".*?</section>', html, flags=re.DOTALL)
        assert m is not None
        voice_section_lower = m.group(0).lower()
        for avoided in (
            "admin ui",
            "admin panel",
            "backoffice",
            "dashboard",
            "smart hub box",
            "windows dev pc",
            "cloud gateway",
            "smart speaker bot",
            "always-recording mic",
            "shared companion device",
            "sensor spam tts",
            "unfiltered llm alert",
            "push notification",
            "home brain",
        ):
            assert avoided not in voice_section_lower, f"Avoided glossary term found: {avoided}"


def test_owner_console_voice_station_workflow_and_non_owner_denial(tmp_path: Path) -> None:
    app = _create_test_app(tmp_path)

    with TestClient(app) as client:
        # 1. Bootstrap Owner and create non-Owner user 'alice'
        owner_token = client.post("/api/v1/owner/auth/setup", json={}).json()["token"]
        owner_headers = {"Authorization": f"Bearer {owner_token}"}

        alice_res = client.post(
            "/api/v1/owner/users",
            headers=owner_headers,
            json={"user_id": "alice", "display_name": "Alice"},
        )
        assert alice_res.status_code == 201
        alice_headers = {"Authorization": f"Bearer {alice_res.json()['token']}"}

        # 2. Voice Station reports live heartbeat with available audio devices
        hb = client.post(
            "/api/v1/voice-station/heartbeat",
            headers=owner_headers,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "listening_state": "listening",
                "mic_available": True,
                "speaker_available": True,
                "active_wake_name": "Aegis",
                "active_stt_engine": "faster-whisper:base",
                "active_tts_engine": "piper",
                "input_devices": [{"id": "usb_mic_1", "name": "USB Speakerphone Mic", "is_default": True}],
                "output_devices": [{"id": "usb_spk_1", "name": "USB Speakerphone Out", "is_default": True}],
                "last_heard_text": "Aegis ơi mở đèn phòng khách",
                "last_wake_matched": True,
                "last_reply_preview": "Đã bật đèn phòng khách.",
                "last_heard_at": "2026-12-18T01:40:00Z",
            },
        )
        assert hb.status_code == 200

        # 3. Owner reads live station cards (including ephemeral live monitor fields)
        stations_res = client.get("/api/v1/voice-station/stations", headers=owner_headers)
        assert stations_res.status_code == 200
        stations = stations_res.json()["stations"]
        assert len(stations) == 1
        st = stations[0]
        assert st["station_id"] == "living_room"
        assert st["room_area"] == "Phòng khách"
        assert st["online"] is True
        assert st["listening_state"] == "listening"
        assert st["mic_available"] is True
        assert st["speaker_available"] is True
        assert st["pending_playback_count"] == 0
        assert st["input_devices"][0]["id"] == "usb_mic_1"
        assert st["output_devices"][0]["id"] == "usb_spk_1"
        assert st["last_heard_text"] == "Aegis ơi mở đèn phòng khách"
        assert st["last_wake_matched"] is True
        assert st["last_reply_preview"] == "Đã bật đèn phòng khách."
        assert st["last_heard_at"] == "2026-12-18T01:40:00Z"

        # 4. Owner reads & saves Voice Station settings (including edge_tts + privacy mute)
        vs_init = client.get("/api/v1/voice-station/settings", headers=owner_headers)
        assert vs_init.status_code == 200
        assert vs_init.json()["stt_model"] == "sherpa-vi"
        assert vs_init.json()["tts_engine"] == "piper"

        bad_stt_vs = client.put(
            "/api/v1/voice-station/settings",
            headers=owner_headers,
            json={"stt_model": "whisper-giant"},
        )
        assert bad_stt_vs.status_code == 400

        small_vs = client.put(
            "/api/v1/voice-station/settings",
            headers=owner_headers,
            json={"stt_model": "small"},
        )
        assert small_vs.status_code == 200
        assert small_vs.json()["stt_model"] == "small"

        bad_vs = client.put(
            "/api/v1/voice-station/settings",
            headers=owner_headers,
            json={"vad_threshold": 1.5},
        )
        assert bad_vs.status_code == 400

        vs_saved = client.put(
            "/api/v1/voice-station/settings",
            headers=owner_headers,
            json={
                "enabled": False,
                "wake_name": "Aegis ơi",
                "wake_aliases": ["ê gít", "a git"],
                "language": "vi",
                "stt_model": "tiny",
                "tts_engine": "edge_tts",
                "tts_voice": "vi-VN-HoaiMyNeural",
                "input_device": "usb_mic_1",
                "output_device": "usb_spk_1",
                "vad_threshold": 0.6,
                "barge_in_enabled": False,
            },
        )
        assert vs_saved.status_code == 200
        vs_body = vs_saved.json()
        assert vs_body["enabled"] is False
        assert vs_body["wake_name"] == "Aegis ơi"
        assert vs_body["wake_aliases"] == ["ê gít", "a git"]
        assert vs_body["tts_engine"] == "edge_tts"
        assert vs_body["input_device"] == "usb_mic_1"
        assert vs_body["output_device"] == "usb_spk_1"
        assert vs_body["vad_threshold"] == 0.6
        assert vs_body["barge_in_enabled"] is False
        assert vs_body["source"] == "database"
        assert vs_body["updated_at"]

        # Station hot-reload config immediately reflects saved settings
        cfg = client.get(
            "/api/v1/voice-station/config",
            headers=owner_headers,
            params={"station_id": "living_room"},
        )
        assert cfg.status_code == 200
        assert cfg.json()["wake_name"] == "Aegis ơi"
        assert cfg.json()["enabled"] is False

        # 5. Owner reads & saves Proactive Announcement settings
        ps_init = client.get("/api/v1/voice-station/proactive-settings", headers=owner_headers)
        assert ps_init.status_code == 200
        assert ps_init.json()["allow_spoken_briefing_on_arrival"] == {}

        bad_ps = client.put(
            "/api/v1/voice-station/proactive-settings",
            headers=owner_headers,
            json={"quiet_hours_start": "25:99"},
        )
        assert bad_ps.status_code == 400

        ps_saved = client.put(
            "/api/v1/voice-station/proactive-settings",
            headers=owner_headers,
            json={
                "proactive_enabled": True,
                "quiet_hours_start": "23:00",
                "quiet_hours_end": "06:30",
                "announcement_cooldown_seconds": 180,
                "arrival_trigger_device_ids": ["ha:binary_sensor.front_door", "ha:person.alice"],
                "person_user_mappings": {"ha:person.alice": "alice"},
                "allow_spoken_briefing_on_arrival": {"owner": False, "alice": True},
            },
        )
        assert ps_saved.status_code == 200
        ps_body = ps_saved.json()
        assert ps_body["quiet_hours_start"] == "23:00"
        assert ps_body["quiet_hours_end"] == "06:30"
        assert ps_body["announcement_cooldown_seconds"] == 180
        assert ps_body["arrival_trigger_device_ids"] == ["ha:binary_sensor.front_door", "ha:person.alice"]
        assert ps_body["person_user_mappings"] == {"ha:person.alice": "alice"}
        assert ps_body["allow_spoken_briefing_on_arrival"] == {"owner": False, "alice": True}
        assert ps_body["source"] == "database"

        # 6. One-click Test Voice queues playback and updates pending_playback_count
        speak_res = client.post(
            "/api/v1/voice-station/test-speak",
            headers=owner_headers,
            json={"station_id": "living_room", "text": "Kiểm tra loa phòng khách."},
        )
        assert speak_res.status_code == 200
        speak_body = speak_res.json()
        assert speak_body["status"] == "queued"
        assert speak_body["item"]["station_id"] == "living_room"
        assert speak_body["item"]["text"] == "Kiểm tra loa phòng khách."

        stations_after_speak = client.get("/api/v1/voice-station/stations", headers=owner_headers).json()["stations"]
        assert stations_after_speak[0]["pending_playback_count"] == 1

        # 7. One-click Test Arrival Announcement (shared_room vs user_opted_in vs respect_rules suppression)
        ann_shared = client.post(
            "/api/v1/voice-station/test-announcement",
            headers=owner_headers,
            json={
                "device_id": "ha:binary_sensor.front_door",
                "station_id": "living_room",
                "respect_rules": False,
            },
        )
        assert ann_shared.status_code == 200
        ann_shared_body = ann_shared.json()
        assert ann_shared_body["status"] == "queued"
        assert ann_shared_body["privacy_scope"] == "shared_room"
        assert ann_shared_body["text"]
        assert ann_shared_body["receipt_seq"] is not None

        ann_opted = client.post(
            "/api/v1/voice-station/test-announcement",
            headers=owner_headers,
            json={
                "device_id": "ha:person.alice",
                "station_id": "living_room",
                "respect_rules": False,
            },
        )
        assert ann_opted.status_code == 200
        ann_opted_body = ann_opted.json()
        assert ann_opted_body["status"] == "queued"
        assert ann_opted_body["privacy_scope"] == "user_opted_in"
        assert ann_opted_body["target_user_id"] == "alice"
        assert ann_opted_body["text"]
        assert ann_opted_body["receipt_seq"] is not None

        # Disable proactive announcements and verify respect_rules=True suppresses cleanly
        assert (
            client.put(
                "/api/v1/voice-station/proactive-settings",
                headers=owner_headers,
                json={"proactive_enabled": False},
            ).status_code
            == 200
        )
        ann_suppressed = client.post(
            "/api/v1/voice-station/test-announcement",
            headers=owner_headers,
            json={
                "device_id": "ha:binary_sensor.front_door",
                "station_id": "living_room",
                "respect_rules": True,
            },
        )
        assert ann_suppressed.status_code == 200
        assert ann_suppressed.json()["status"] == "suppressed"
        assert ann_suppressed.json()["outcome"] == "suppressed_disabled"

        # 8. Owner can configure Bridge Access Policy directly for built-in shared_room principal
        sr_pol_put = client.put(
            "/api/v1/owner/bridges/access-policy/shared_room",
            headers=owner_headers,
            json={"areas": ["Phòng khách"], "device_ids": ["ha:light.living_room"]},
        )
        assert sr_pol_put.status_code == 200
        sr_pol_get = client.get(
            "/api/v1/owner/bridges/access-policy/shared_room",
            headers=owner_headers,
        )
        assert sr_pol_get.status_code == 200
        assert sr_pol_get.json()["areas"] == ["Phòng khách"]
        assert sr_pol_get.json()["device_ids"] == ["ha:light.living_room"]

        # 9. Non-Owner ('alice') receives 403 and anonymous receives 401 on every management endpoint
        management_calls: list[tuple[str, str, dict[str, Any] | None]] = [
            ("GET", "/api/v1/voice-station/stations", None),
            ("GET", "/api/v1/voice-station/settings", None),
            ("PUT", "/api/v1/voice-station/settings", {"wake_name": "Hack"}),
            ("GET", "/api/v1/voice-station/proactive-settings", None),
            ("PUT", "/api/v1/voice-station/proactive-settings", {"proactive_enabled": False}),
            ("POST", "/api/v1/voice-station/test-speak", {"text": "Unauthorized"}),
            ("POST", "/api/v1/voice-station/test-announcement", {"respect_rules": False}),
        ]
        for method, path, payload in management_calls:
            anon_resp = client.request(method, path, json=payload)
            assert anon_resp.status_code == 401, f"Expected 401 for anon {method} {path}, got {anon_resp.status_code}"
            alice_resp = client.request(method, path, headers=alice_headers, json=payload)
            assert alice_resp.status_code == 403, f"Expected 403 for alice {method} {path}, got {alice_resp.status_code}"

        # 9. Audit receipt chain remains cryptographically valid
        rec_res = client.get("/api/v1/owner/receipts", headers=owner_headers).json()
        assert rec_res["verification"]["valid"] is True
        tool_names = {r.get("tool_name") for r in rec_res["receipts"]}
        assert "update_voice_station_settings" in tool_names
        assert "update_proactive_announcement_settings" in tool_names
        assert "voice_station_test_speak" in tool_names

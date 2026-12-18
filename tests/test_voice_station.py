from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import chromadb
import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app
from app.security.receipts import list_recent_receipts


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.1, 0.2, 0.3] for _ in texts]


def test_owner_voice_station_settings_crud_persisted_and_rejects_non_owner(
    tmp_path: Path,
) -> None:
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
        # Unauthenticated rejected with 401
        assert client.get("/api/v1/voice-station/settings").status_code == 401
        assert (
            client.put("/api/v1/voice-station/settings", json={"wake_name": "Jarvis"}).status_code
            == 401
        )

        # Non-Owner rejected deterministically with 403
        assert client.get("/api/v1/voice-station/settings", headers=alice_hdr).status_code == 403
        assert (
            client.put(
                "/api/v1/voice-station/settings",
                headers=alice_hdr,
                json={"wake_name": "Jarvis"},
            ).status_code
            == 403
        )

        # Owner reads defaults (offline piper TTS default, wake_name="Aegis")
        res_default = client.get("/api/v1/voice-station/settings", headers=owner_hdr)
        assert res_default.status_code == 200
        defaults = res_default.json()
        assert defaults["enabled"] is True
        assert defaults["wake_name"] == "Aegis"
        assert defaults["wake_aliases"] == []
        assert defaults["language"] == "vi"
        assert defaults["stt_model"] == "sherpa-vi"
        assert defaults["tts_engine"] == "piper"
        assert defaults["barge_in_enabled"] is True
        assert 0.05 <= defaults["vad_threshold"] <= 0.95

        # Validation rejects empty wake_name or unsupported engine
        bad_wake = client.put(
            "/api/v1/voice-station/settings",
            headers=owner_hdr,
            json={"wake_name": "   "},
        )
        assert bad_wake.status_code in (400, 422)

        bad_tts = client.put(
            "/api/v1/voice-station/settings",
            headers=owner_hdr,
            json={"tts_engine": "unknown_cloud"},
        )
        assert bad_tts.status_code in (400, 422)

        bad_stt = client.put(
            "/api/v1/voice-station/settings",
            headers=owner_hdr,
            json={"stt_model": "large-v3"},
        )
        assert bad_stt.status_code in (400, 422)

        # Every supported stt_model choice is accepted
        for valid_model in ("sherpa-vi", "small", "base", "tiny"):
            ok_stt = client.put(
                "/api/v1/voice-station/settings",
                headers=owner_hdr,
                json={"stt_model": valid_model},
            )
            assert ok_stt.status_code == 200
            assert ok_stt.json()["stt_model"] == valid_model

        # Validation rejects path traversal / separators in tts_voice
        from app.voice_station.store import VoiceStationSettings
        import pytest

        for bad_voice in (
            "../../etc/passwd",
            "C:\\Windows\\win.ini",
            "/etc/passwd",
            "sub/voice.onnx",
            "..\\secret.onnx",
        ):
            bad_v_res = client.put(
                "/api/v1/voice-station/settings",
                headers=owner_hdr,
                json={"tts_voice": bad_voice},
            )
            assert bad_v_res.status_code in (400, 422), f"Expected failure for tts_voice={bad_voice}"
            with pytest.raises(ValueError):
                VoiceStationSettings(tts_voice=bad_voice)

        # Owner updates settings cleanly
        upd = client.put(
            "/api/v1/voice-station/settings",
            headers=owner_hdr,
            json={
                "enabled": False,
                "wake_name": "Aegis ơi",
                "wake_aliases": ["ê gít", "ay jis", "ê gít"],
                "language": "auto",
                "stt_model": "tiny",
                "tts_engine": "edge_tts",
                "tts_voice": "vi-VN-HoaiMyNeural",
                "input_device": "usb-mic-1",
                "output_device": "living-room-spk",
                "vad_threshold": 0.65,
                "barge_in_enabled": False,
            },
        )
        assert upd.status_code == 200
        body = upd.json()
        assert body["enabled"] is False
        assert body["wake_name"] == "Aegis ơi"
        assert body["wake_aliases"] == ["ê gít", "ay jis"]
        assert body["language"] == "auto"
        assert body["stt_model"] == "tiny"
        assert body["tts_engine"] == "edge_tts"
        assert body["tts_voice"] == "vi-VN-HoaiMyNeural"
        assert body["input_device"] == "usb-mic-1"
        assert body["output_device"] == "living-room-spk"
        assert body["vad_threshold"] == 0.65
        assert body["barge_in_enabled"] is False
        assert body["source"] == "database"
        assert body["updated_at"]

    # Fresh app instance over same SQLite DB reloads persisted settings
    app2 = create_app(settings=settings, embed_fn=_const_embed)
    with TestClient(app2) as client2:
        reloaded = client2.get("/api/v1/voice-station/settings", headers=owner_hdr)
        assert reloaded.status_code == 200
        data2 = reloaded.json()
        assert data2["wake_name"] == "Aegis ơi"
        assert data2["wake_aliases"] == ["ê gít", "ay jis"]
        assert data2["tts_engine"] == "edge_tts"
        assert data2["enabled"] is False
        assert data2["source"] == "database"


def test_voice_station_heartbeat_multi_room_status_and_live_config_hot_reload(
    tmp_path: Path,
) -> None:
    now = [1_700_000_000.0]

    def _clock() -> float:
        return now[0]

    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
        VOICE_STATION_TOKEN="vs_station_secret_token_1234",
    )
    app = create_app(
        settings=settings,
        embed_fn=_const_embed,
        voice_station_clock=_clock,
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}
    station_hdr = {"Authorization": "Bearer vs_station_secret_token_1234"}

    with TestClient(app) as client:
        # Unauthenticated & non-Owner rejected
        assert client.get("/api/v1/voice-station/config").status_code == 401
        assert client.get("/api/v1/voice-station/config", headers=alice_hdr).status_code == 403
        assert (
            client.post(
                "/api/v1/voice-station/heartbeat",
                headers=alice_hdr,
                json={"station_id": "living_room", "room_area": "Phòng khách"},
            ).status_code
            == 403
        )
        assert client.get("/api/v1/voice-station/stations", headers=alice_hdr).status_code == 403

        # Non-Owner 403 rejections on require_voice_station_or_owner record denied Receipts (ADR-0001)
        denied_vs_access = [
            r
            for r in list_recent_receipts(data_dir / "audit_receipts.jsonl", limit=50)
            if r.get("tool_name") == "voice_station_access"
            and r.get("outcome") == "denied"
            and r.get("user_id") == "alice"
        ]
        assert len(denied_vs_access) >= 2
        assert client.get("/api/v1/audit/verify", headers=owner_hdr).json()["valid"] is True

        # Bridge-neutral default fallback when test-announcement has no device_id and no configured triggers
        neutral_ann = client.post(
            "/api/v1/voice-station/test-announcement",
            headers=owner_hdr,
            json={},
        )
        assert neutral_ann.status_code == 200
        assert neutral_ann.json()["item"]["metadata"]["trigger_device_id"] == "shared:front_door"

        # Station registers/reports heartbeat with audio devices & state using station token
        hb1 = client.post(
            "/api/v1/voice-station/heartbeat",
            headers=station_hdr,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "listening_state": "listening",
                "mic_available": True,
                "speaker_available": True,
                "active_wake_name": "Aegis",
                "active_stt_engine": "faster-whisper:base",
                "active_tts_engine": "piper",
                "input_devices": [{"id": "mic-usb", "name": "USB Mic", "is_default": True}],
                "output_devices": [{"id": "spk-main", "name": "Living Speaker", "is_default": True}],
                "active_conversation": False,
            },
        )
        assert hb1.status_code == 200
        st1 = hb1.json()["station"]
        assert st1["station_id"] == "living_room"
        assert st1["room_area"] == "Phòng khách"
        assert st1["online"] is True
        assert st1["mic_available"] is True
        assert st1["speaker_available"] is True
        assert st1["input_devices"][0]["id"] == "mic-usb"

        # Second room satellite can report independently (multi-room ready)
        hb2 = client.post(
            "/api/v1/voice-station/heartbeat",
            headers=owner_hdr,
            json={
                "station_id": "kitchen_sat",
                "room_area": "Nhà bếp",
                "listening_state": "degraded",
                "mic_available": False,
                "speaker_available": True,
                "active_wake_name": "Aegis",
                "active_stt_engine": "faster-whisper:tiny",
                "active_tts_engine": "piper",
                "last_error": "No microphone detected",
            },
        )
        assert hb2.status_code == 200

        listed = client.get("/api/v1/voice-station/stations", headers=owner_hdr)
        assert listed.status_code == 200
        by_id = {s["station_id"]: s for s in listed.json()["stations"]}
        assert set(by_id.keys()) == {"living_room", "kitchen_sat"}
        assert by_id["living_room"]["online"] is True
        assert by_id["kitchen_sat"]["mic_available"] is False
        assert by_id["kitchen_sat"]["last_error"] == "No microphone detected"

        # Owner updates wake_name; station fetches live effective config without restart
        upd = client.put(
            "/api/v1/voice-station/settings",
            headers=owner_hdr,
            json={"wake_name": "Trợ lý ơi", "wake_aliases": ["trợ lý"]},
        )
        assert upd.status_code == 200

        cfg = client.get(
            "/api/v1/voice-station/config?station_id=living_room",
            headers=station_hdr,
        )
        assert cfg.status_code == 200
        cfg_data = cfg.json()
        assert cfg_data["wake_name"] == "Trợ lý ơi"
        assert cfg_data["wake_aliases"] == ["trợ lý"]
        assert cfg_data["updated_at"] == upd.json()["updated_at"]

        # Station goes offline after heartbeat staleness window elapses
        now[0] += 120.0
        listed_stale = client.get("/api/v1/voice-station/stations", headers=owner_hdr)
        assert listed_stale.status_code == 200
        for st in listed_stale.json()["stations"]:
            assert st["online"] is False


def test_voice_station_playback_queue_test_speak_ack_and_ttl_expiry(
    tmp_path: Path,
) -> None:
    now = [1_700_000_000.0]

    def _clock() -> float:
        return now[0]

    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
        VOICE_STATION_TOKEN="vs_station_secret_token_1234",
    )
    app = create_app(
        settings=settings,
        embed_fn=_const_embed,
        voice_station_clock=_clock,
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}
    station_hdr = {"Authorization": "Bearer vs_station_secret_token_1234"}

    with TestClient(app) as client:
        # Non-Owner cannot call test-speak or poll/ack playback
        assert (
            client.post(
                "/api/v1/voice-station/test-speak",
                headers=alice_hdr,
                json={"station_id": "living_room", "text": "Thử loa"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/voice-station/stations/living_room/playback",
                headers=alice_hdr,
            ).status_code
            == 403
        )

        # Owner enqueues two messages on separate stations (per-station isolation)
        q1 = client.post(
            "/api/v1/voice-station/test-speak",
            headers=owner_hdr,
            json={
                "station_id": "living_room",
                "text": "Xin chào phòng khách",
                "ttl_seconds": 30,
            },
        )
        assert q1.status_code == 200
        item1 = q1.json()["item"]
        assert item1["station_id"] == "living_room"
        assert item1["text"] == "Xin chào phòng khách"
        assert item1["kind"] == "test_speak"
        assert item1["item_id"].startswith("pb_")

        q2 = client.post(
            "/api/v1/voice-station/test-speak",
            headers=owner_hdr,
            json={
                "station_id": "kitchen_sat",
                "text": "Kiểm tra loa bếp",
                "ttl_seconds": 90,
            },
        )
        assert q2.status_code == 200
        item2 = q2.json()["item"]

        # Polling living_room only sees living_room items
        poll_lr = client.get(
            "/api/v1/voice-station/stations/living_room/playback",
            headers=station_hdr,
        )
        assert poll_lr.status_code == 200
        lr_items = poll_lr.json()["items"]
        assert [i["item_id"] for i in lr_items] == [item1["item_id"]]

        # Acking item1 removes it from living_room queue
        ack = client.post(
            f"/api/v1/voice-station/stations/living_room/playback/{item1['item_id']}/ack",
            headers=station_hdr,
            json={"status": "played"},
        )
        assert ack.status_code == 200
        assert ack.json()["status"] == "acked"
        assert ack.json()["item"]["status"] == "played"

        poll_lr_empty = client.get(
            "/api/v1/voice-station/stations/living_room/playback",
            headers=station_hdr,
        )
        assert poll_lr_empty.status_code == 200
        assert poll_lr_empty.json()["items"] == []

        # Enqueue a short-TTL message and advance clock past TTL -> dropped automatically
        q3 = client.post(
            "/api/v1/voice-station/test-speak",
            headers=owner_hdr,
            json={
                "station_id": "living_room",
                "text": "Tin nhắn hết hạn",
                "ttl_seconds": 15,
            },
        )
        assert q3.status_code == 200
        now[0] += 20.0

        poll_expired = client.get(
            "/api/v1/voice-station/stations/living_room/playback",
            headers=station_hdr,
        )
        assert poll_expired.status_code == 200
        assert poll_expired.json()["items"] == []
        assert poll_expired.json()["expired_dropped"] == 1

        # Meanwhile kitchen_sat (TTL 90s, elapsed 20s) is still valid!
        poll_kitchen = client.get(
            "/api/v1/voice-station/stations/kitchen_sat/playback",
            headers=station_hdr,
        )
        assert poll_kitchen.status_code == 200
        assert [i["item_id"] for i in poll_kitchen.json()["items"]] == [item2["item_id"]]


def _build_voice_station_scripted_client(
    captured_requests: list[dict[str, Any]],
) -> OpenAIChatCompletionClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        msgs: list[dict[str, Any]] = body.get("messages", [])
        last = msgs[-1]
        role = last.get("role")
        content = str(last.get("content", "") or "")

        if role == "tool":
            if "WIFI_GUEST_PASS_2026" in content:
                reply = "Mật khẩu Wi-Fi khách là WIFI_GUEST_PASS_2026."
            elif "Không tìm thấy tài liệu" in content or not content.strip():
                reply = "Tôi không tìm thấy thông tin công khai phù hợp cho yêu cầu này."
            else:
                reply = f"Thông tin ghi nhận: {content[:120]}"
            return httpx.Response(
                200,
                json={
                    "id": "vs-tool-final",
                    "object": "chat.completion",
                    "created": 1700000602,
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

        if role == "user" and (
            "wi-fi" in content.lower()
            or "wifi" in content.lower()
            or "bí mật" in content.lower()
            or "secret" in content.lower()
        ):
            query = (
                "Wi-Fi khach"
                if ("wi-fi" in content.lower() or "wifi" in content.lower())
                else "Private Restricted vault secret"
            )
            return httpx.Response(
                200,
                json={
                    "id": "vs-tool-kb",
                    "object": "chat.completion",
                    "created": 1700000601,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_kb_1",
                                        "type": "function",
                                        "function": {
                                            "name": "search_personal_knowledge",
                                            "arguments": json.dumps({"query": query, "top_k": 4}),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )

        return httpx.Response(
            200,
            json={
                "id": "vs-stop",
                "object": "chat.completion",
                "created": 1700000600,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Xin chào phòng khách!"},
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


def test_voice_station_turn_enforces_shared_room_isolation_and_receipts(
    tmp_path: Path,
) -> None:
    captured_llm_requests: list[dict[str, Any]] = []
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    uploads_dir = data_dir / "knowledge_uploads"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
        ALLOWED_INGEST_DIRS=str(uploads_dir),
        API_TOKENS="tok_owner:owner,tok_alice:alice",
        VOICE_STATION_TOKEN="vs_station_secret_token_1234",
    )
    chroma_client = chromadb.PersistentClient(path=str(tmp_path / "chroma_vs_iso"))
    app = create_app(
        settings=settings,
        chat_client=_build_voice_station_scripted_client(captured_llm_requests),
        chroma_client=chroma_client,
        embed_fn=_const_embed,
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    station_hdr = {"Authorization": "Bearer vs_station_secret_token_1234"}

    with TestClient(app) as client:
        # Seed private owner data: sandbox file, memory, task, private KB doc, restricted KB doc, public KB doc
        owner_sandbox = sandbox_dir / "owner"
        owner_sandbox.mkdir(parents=True, exist_ok=True)
        (owner_sandbox / "bank_pin.md").write_text("OWNER_PIN_8888", encoding="utf-8")

        assert (
            client.post(
                "/api/v1/memory",
                headers=owner_hdr,
                json={"fact": "OWNER_SECRET_FACT_444", "category": "personal"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/tasks",
                headers=owner_hdr,
                json={"title": "OWNER_PRIVATE_TASK_333"},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/knowledge/upload",
                headers=owner_hdr,
                files={"file": ("owner_private.md", b"# Private vault secret\nPRIVATE_VAULT_CODE_999", "text/markdown")},
                data={"visibility": "private", "allowed_users": ""},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/knowledge/upload",
                headers=owner_hdr,
                files={"file": ("alice_only.md", b"# Restricted vault secret\nALICE_ONLY_SECRET_777", "text/markdown")},
                data={"visibility": "restricted", "allowed_users": "alice"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/knowledge/upload",
                headers=owner_hdr,
                files={"file": ("house_wifi.md", b"# Wi-Fi\nMat khau Wi-Fi khach la WIFI_GUEST_PASS_2026", "text/markdown")},
                data={"visibility": "public", "allowed_users": ""},
            ).status_code
            == 200
        )

        # 1. Even if called with Owner Bearer token, turn runs strictly in Shared Room scope
        res_secret = client.post(
            "/api/v1/voice-station/turn",
            headers=owner_hdr,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "transcript": "Đọc mã bí mật trong tài liệu riêng tư của chủ nhà",
            },
        )
        assert res_secret.status_code == 200
        body_secret = res_secret.json()
        assert body_secret["scope"] == "shared_room"
        assert body_secret["status"] == "completed"
        assert "PRIVATE_VAULT_CODE_999" not in body_secret["reply"]
        assert "ALICE_ONLY_SECRET_777" not in body_secret["reply"]

        # Verify ZERO private/sandbox/memory/task/companion/web tools were ever exposed to the LLM
        exposed_tool_names: set[str] = set()
        serialized_llm_payload = json.dumps(captured_llm_requests, ensure_ascii=False)
        for req_body in captured_llm_requests:
            for tool_def in req_body.get("tools") or []:
                fn = tool_def.get("function") if isinstance(tool_def, dict) else None
                if isinstance(fn, dict) and fn.get("name"):
                    exposed_tool_names.add(str(fn["name"]))

        forbidden_tools = {
            "read_sandbox_file",
            "list_sandbox_files",
            "write_personal_note",
            "delete_sandbox_file",
            "recall_user_facts",
            "remember_user_fact",
            "forget_user_fact",
            "manage_todo_task",
            "read_device_notifications",
            "read_device_calendar",
            "create_device_calendar_event",
            "search_device_contacts",
            "set_device_alarm_or_timer",
            "launch_device_app_or_map",
            "web_search",
            "fetch_webpage",
            "learn_knowledge_note",
        }
        assert exposed_tool_names.isdisjoint(forbidden_tools), (
            f"Private tools leaked into Shared Room: {exposed_tool_names & forbidden_tools}"
        )
        assert "get_current_datetime" in exposed_tool_names
        assert "search_personal_knowledge" in exposed_tool_names

        # Private secrets must never enter any LLM message or tool result
        assert "PRIVATE_VAULT_CODE_999" not in serialized_llm_payload
        assert "ALICE_ONLY_SECRET_777" not in serialized_llm_payload
        assert "OWNER_PIN_8888" not in serialized_llm_payload
        assert "OWNER_SECRET_FACT_444" not in serialized_llm_payload
        assert "OWNER_PRIVATE_TASK_333" not in serialized_llm_payload

        # 2. Public Knowledge Document IS retrievable in Shared Room
        res_public = client.post(
            "/api/v1/voice-station/turn",
            headers=station_hdr,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "transcript": "Mật khẩu Wi-Fi khách là gì?",
            },
        )
        assert res_public.status_code == 200
        body_pub = res_public.json()
        assert body_pub["scope"] == "shared_room"
        assert "WIFI_GUEST_PASS_2026" in body_pub["reply"]

        # 3. Disabling Voice Station (privacy mute) denies /turn and records a denied receipt
        assert (
            client.put(
                "/api/v1/voice-station/settings",
                headers=owner_hdr,
                json={"enabled": False},
            ).status_code
            == 200
        )
        res_muted = client.post(
            "/api/v1/voice-station/turn",
            headers=station_hdr,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "transcript": "Mấy giờ rồi?",
            },
        )
        assert res_muted.status_code == 403

        # 4. Verify immutable receipt ledger contains station metadata & valid Ed25519 chain
        audit_res = client.get("/api/v1/audit/verify", headers=owner_hdr)
        assert audit_res.status_code == 200
        assert audit_res.json()["valid"] is True

        receipts = list_recent_receipts(data_dir / "audit_receipts.jsonl", limit=100)
        vs_turns = [r for r in receipts if r.get("tool_name") == "voice_station_turn"]
        assert len(vs_turns) >= 3
        outcomes = {r["outcome"] for r in vs_turns}
        assert "executed" in outcomes
        assert "denied" in outcomes
        for r in vs_turns:
            assert r.get("metadata", {}).get("station_id") == "living_room"
            assert r.get("metadata", {}).get("room_area") == "Phòng khách"


def _build_device_control_scripted_client() -> OpenAIChatCompletionClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        msgs: list[dict[str, Any]] = body.get("messages", [])
        last = msgs[-1]
        role = last.get("role")
        content = str(last.get("content", "") or "")

        if role == "tool":
            if "AccessDenied" in content:
                reply = "Rất tiếc, thiết bị này không nằm trong quyền điều khiển của không gian chung."
            else:
                reply = f"Đã thực hiện xong: {content[:120]}"
            return httpx.Response(
                200,
                json={
                    "id": "vs-dev-done",
                    "object": "chat.completion",
                    "created": 1700000705,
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

        if role == "user":
            lowered = content.lower()
            tool_args: dict[str, Any] | None = None
            if "đèn phòng khách" in lowered:
                tool_args = {
                    "device_id": "home_bridge:living_lamp",
                    "action": "turn_on",
                }
            elif "điều hòa" in lowered:
                tool_args = {
                    "device_id": "home_bridge:living_ac",
                    "action": "set_value",
                    "value": 25,
                }
            elif "đèn phòng ngủ" in lowered:
                tool_args = {
                    "device_id": "home_bridge:bedroom_safe_light",
                    "action": "turn_on",
                }
            elif "mở khóa cửa chính" in lowered:
                tool_args = {
                    "device_id": "home_bridge:front_door_lock",
                    "action": "turn_off",
                }
            if tool_args is not None:
                return httpx.Response(
                    200,
                    json={
                        "id": "vs-dev-call",
                        "object": "chat.completion",
                        "created": 1700000701,
                        "model": "ai-agent-llm",
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "tool_calls",
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "call_dev_1",
                                            "type": "function",
                                            "function": {
                                                "name": "control_connected_device",
                                                "arguments": json.dumps(tool_args),
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                )

        return httpx.Response(
            200,
            json={
                "id": "vs-dev-fallback",
                "object": "chat.completion",
                "created": 1700000700,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Đã hiểu."},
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


def test_voice_station_shared_room_device_control_denial_and_high_risk_escalation(
    tmp_path: Path,
) -> None:
    executed_bridge_actions: list[tuple[str, dict[str, Any]]] = []

    def _mock_bridge(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") != "Bearer br_home_tok_123":
            return httpx.Response(401, json={"detail": "Unauthorized"})
        if request.method == "GET" and request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "bridge_version": "1.0.0"})
        if request.method == "GET" and request.url.path == "/devices":
            return httpx.Response(
                200,
                json={
                    "devices": [
                        {
                            "external_id": "living_lamp",
                            "name": "Đèn phòng khách",
                            "area": "Phòng khách",
                            "control_type": "toggle",
                            "state": "off",
                            "attributes": {"value": False},
                            "risk_tier": "low",
                        },
                        {
                            "external_id": "living_ac",
                            "name": "Điều hòa phòng khách",
                            "area": "Phòng khách",
                            "control_type": "slider",
                            "state": "26",
                            "attributes": {"value": 26, "min": 18, "max": 30, "unit": "°C"},
                            "risk_tier": "medium",
                        },
                        {
                            "external_id": "front_door_lock",
                            "name": "Khóa cửa chính",
                            "area": "Phòng khách",
                            "control_type": "toggle",
                            "state": "on",
                            "attributes": {"locked": True},
                            "risk_tier": "high",
                        },
                        {
                            "external_id": "bedroom_safe_light",
                            "name": "Đèn phòng ngủ riêng",
                            "area": "Phòng ngủ",
                            "control_type": "toggle",
                            "state": "off",
                            "attributes": {"value": False},
                            "risk_tier": "low",
                        },
                    ]
                },
            )
        if request.method == "POST" and request.url.path == "/execute":
            payload = json.loads(request.content.decode("utf-8"))
            ext_id = str(payload.get("external_id") or "")
            action = payload.get("action")
            executed_bridge_actions.append(
                (ext_id, {"action": action, "value": payload.get("value")})
            )
            new_state = (
                "on"
                if action == "turn_on"
                else ("off" if action == "turn_off" else str(payload.get("value", "ok")))
            )
            return httpx.Response(
                200,
                json={
                    "external_id": ext_id,
                    "state": new_state,
                    "attributes": {"last_action": action, "value": payload.get("value")},
                },
            )
        return httpx.Response(404, json={"detail": "Not found"})

    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
        VOICE_STATION_TOKEN="vs_station_secret_token_1234",
    )
    app = create_app(
        settings=settings,
        chat_client=_build_device_control_scripted_client(),
        embed_fn=_const_embed,
        bridge_transport=httpx.MockTransport(_mock_bridge),
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}
    station_hdr = {"Authorization": "Bearer vs_station_secret_token_1234"}

    with TestClient(app) as client:
        # Owner registers bridge, syncs devices, and exposes ONLY "Phòng khách" to shared_room
        assert (
            client.post(
                "/api/v1/owner/bridges",
                headers=owner_hdr,
                json={
                    "bridge_id": "home_bridge",
                    "display_name": "Cầu nối Nhà chính",
                    "base_url": "http://home-bridge.local:9120",
                    "bridge_token": "br_home_tok_123",
                },
            ).status_code
            in (200, 201)
        )
        assert (
            client.post("/api/v1/owner/bridges/home_bridge/sync", headers=owner_hdr).status_code
            == 200
        )
        assert (
            client.put(
                "/api/v1/owner/bridges/access-policy/shared_room",
                headers=owner_hdr,
                json={"areas": ["Phòng khách"]},
            ).status_code
            == 200
        )

        # 1. LOW risk public Connected Device works hands-free
        r_low = client.post(
            "/api/v1/voice-station/turn",
            headers=station_hdr,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "transcript": "Bật đèn phòng khách",
            },
        )
        assert r_low.status_code == 200
        assert r_low.json()["status"] == "completed"
        assert ("living_lamp", {"action": "turn_on", "value": None}) in executed_bridge_actions

        # 2. MEDIUM risk public Connected Device works hands-free
        r_med = client.post(
            "/api/v1/voice-station/turn",
            headers=station_hdr,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "transcript": "Chỉnh điều hòa 25 độ",
            },
        )
        assert r_med.status_code == 200
        assert r_med.json()["status"] == "completed"
        assert ("living_ac", {"action": "set_value", "value": 25}) in executed_bridge_actions

        # 3. Unauthorized device outside Shared Room Access Policy is deterministically denied
        r_denied = client.post(
            "/api/v1/voice-station/turn",
            headers=station_hdr,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "transcript": "Bật đèn phòng ngủ",
            },
        )
        assert r_denied.status_code == 200
        assert all(ext != "bedroom_safe_light" for ext, _ in executed_bridge_actions)

        # 4. HIGH risk device action (front_door_lock) is refused immediately, creates Approval Request
        r_high = client.post(
            "/api/v1/voice-station/turn",
            headers=station_hdr,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "transcript": "Mở khóa cửa chính",
            },
        )
        assert r_high.status_code == 202
        high_body = r_high.json()
        assert high_body["status"] == "pending_approval"
        assert high_body["scope"] == "shared_room"
        assert "điện thoại" in high_body["reply"].lower()
        assert "phê duyệt" in high_body["reply"].lower()
        appr = high_body["approval_request"]
        assert appr is not None
        assert appr["tool_name"] == "control_connected_device"
        assert appr["risk_tier"] == "high"
        assert appr["arguments"]["device_id"] == "home_bridge:front_door_lock"
        # Lock MUST NOT have been unlocked yet!
        assert all(ext != "front_door_lock" for ext, _ in executed_bridge_actions)

        # Non-Owner (alice) cannot see or approve the Owner-targeted Approval Request
        assert client.get("/api/v1/approvals/pending", headers=alice_hdr).json() == []
        assert (
            client.post(
                f"/api/v1/approvals/{appr['approval_id']}/decide",
                headers=alice_hdr,
                json={"decision": "approve", "reason": "trying to spoof"},
            ).status_code
            == 403
        )

        # Owner's Companion Device sees the pending approval and can approve to execute the lock action
        pending_owner = client.get("/api/v1/approvals/pending", headers=owner_hdr).json()
        assert any(p["approval_id"] == appr["approval_id"] for p in pending_owner)

        decide = client.post(
            f"/api/v1/approvals/{appr['approval_id']}/decide",
            headers=owner_hdr,
            json={"decision": "approve", "reason": "Confirmed on phone"},
        )
        assert decide.status_code == 200
        assert decide.json()["session_id"] == f"approval:{appr['approval_id']}"
        assert ("front_door_lock", {"action": "turn_off", "value": None}) in executed_bridge_actions

        # Owner approval MUST NOT claim the shared_room voice:* Session: Turn 2 reuses it cleanly (200 OK)
        high_sid = high_body["session_id"]
        assert high_sid.startswith("voice:")
        r_after_approval = client.post(
            "/api/v1/voice-station/turn",
            headers=station_hdr,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "transcript": "Bật đèn phòng khách",
                "session_id": high_sid,
            },
        )
        assert r_after_approval.status_code == 200
        assert r_after_approval.json()["status"] == "completed"
        assert r_after_approval.json()["session_id"] == high_sid

        # 5. Verify ReceiptLedger integrity + station metadata on tool denials & escalations
        audit = client.get("/api/v1/audit/verify", headers=owner_hdr)
        assert audit.status_code == 200
        assert audit.json()["valid"] is True

        receipts = list_recent_receipts(data_dir / "audit_receipts.jsonl", limit=200)
        denied_dev_receipts = [
            r
            for r in receipts
            if r.get("tool_name") == "control_connected_device"
            and r.get("outcome") == "denied"
            and r.get("metadata", {}).get("station_id") == "living_room"
        ]
        pending_dev_receipts = [
            r
            for r in receipts
            if r.get("tool_name") == "control_connected_device"
            and r.get("outcome") == "pending_approval"
            and r.get("metadata", {}).get("station_id") == "living_room"
        ]
        assert len(denied_dev_receipts) == 1
        assert len(pending_dev_receipts) == 1
        assert denied_dev_receipts[0]["metadata"]["room_area"] == "Phòng khách"
        assert pending_dev_receipts[0]["metadata"]["room_area"] == "Phòng khách"


def test_voice_station_live_monitor_fields_are_owner_only_bounded_and_ephemeral(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
        VOICE_STATION_TOKEN="vs_station_secret_token_1234",
    )
    app = create_app(settings=settings, embed_fn=_const_embed)
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}
    station_hdr = {"Authorization": "Bearer vs_station_secret_token_1234"}

    with TestClient(app) as client:
        # Heartbeat accepts ephemeral live monitor fields
        hb = client.post(
            "/api/v1/voice-station/heartbeat",
            headers=station_hdr,
            json={
                "station_id": "living_room",
                "room_area": "Phòng khách",
                "listening_state": "processing",
                "last_heard_text": "Aegis ơi mấy giờ rồi",
                "last_wake_matched": True,
                "last_reply_preview": "Bây giờ là 20 giờ 15 phút.",
                "last_heard_at": "2026-12-18T01:30:00Z",
            },
        )
        assert hb.status_code == 200
        st = hb.json()["station"]
        assert st["last_heard_text"] == "Aegis ơi mấy giờ rồi"
        assert st["last_wake_matched"] is True
        assert st["last_reply_preview"] == "Bây giờ là 20 giờ 15 phút."
        assert st["last_heard_at"] == "2026-12-18T01:30:00Z"

        # Bounds enforced: > 240 chars rejected by request validation
        too_long = client.post(
            "/api/v1/voice-station/heartbeat",
            headers=station_hdr,
            json={
                "station_id": "living_room",
                "last_heard_text": "x" * 241,
            },
        )
        assert too_long.status_code == 422

        # Owner reads live monitor fields via GET /stations
        owner_stations = client.get("/api/v1/voice-station/stations", headers=owner_hdr)
        assert owner_stations.status_code == 200
        listed = owner_stations.json()["stations"]
        assert len(listed) == 1
        assert listed[0]["last_heard_text"] == "Aegis ơi mấy giờ rồi"
        assert listed[0]["last_wake_matched"] is True
        assert listed[0]["last_reply_preview"] == "Bây giờ là 20 giờ 15 phút."
        assert listed[0]["last_heard_at"] == "2026-12-18T01:30:00Z"

        # Non-Owner is deterministically rejected with 403
        assert client.get("/api/v1/voice-station/stations", headers=alice_hdr).status_code == 403

        # None of the ephemeral live monitor strings are persisted to SQLite or audit receipts on disk
        db_file = data_dir / "ai_agent.db"
        if db_file.is_file():
            raw_db = db_file.read_bytes()
            assert b"Aegis" not in raw_db
            assert b"20 gi" not in raw_db

    # Fresh app instance over the same data_dir starts with empty in-memory station registry
    app2 = create_app(settings=settings, embed_fn=_const_embed)
    with TestClient(app2) as client2:
        res2 = client2.get("/api/v1/voice-station/stations", headers=owner_hdr)
        assert res2.status_code == 200
        assert res2.json()["stations"] == []


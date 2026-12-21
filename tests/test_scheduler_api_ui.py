from __future__ import annotations

import re
import shutil
import subprocess
from datetime import datetime, timezone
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


def _build_stub_chat_client(reply_text: str = "Tóm tắt lịch trình đã hoàn tất.") -> OpenAIChatCompletionClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(
            200,
            json={
                "id": "c-sched-api",
                "object": "chat.completion",
                "created": 1700000700,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": reply_text,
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


def _create_test_app(
    tmp_path: Path,
    *,
    reply_text: str = "Tóm tắt lịch trình đã hoàn tất.",
    now_utc: datetime | None = None,
    web_transport: httpx.AsyncBaseTransport | None = None,
) -> Any:
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    uploads_dir = data_dir / "knowledge_uploads"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
        ALLOWED_INGEST_DIRS=str(uploads_dir),
        searxng_base_url="http://searxng.local:8080" if web_transport is not None else "",
    )
    chroma_client = chromadb.EphemeralClient()
    fixed_clock = (lambda: now_utc) if now_utc is not None else None
    return create_app(
        settings=settings,
        chat_client=_build_stub_chat_client(reply_text),
        chroma_client=chroma_client,
        embed_fn=_const_embed,
        web_transport=web_transport,
        scheduler_clock=fixed_clock,
        enable_scheduler=False,
    )


def _bootstrap_owner_and_alice(client: TestClient) -> tuple[dict[str, str], dict[str, str]]:
    owner_token = client.post("/api/v1/owner/auth/setup", json={}).json()["token"]
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    alice_res = client.post(
        "/api/v1/owner/users",
        headers=owner_headers,
        json={"user_id": "alice", "display_name": "Alice"},
    )
    assert alice_res.status_code == 201
    alice_headers = {"Authorization": f"Bearer {alice_res.json()['token']}"}
    return owner_headers, alice_headers


def test_scheduler_endpoints_enforce_owner_only_auth(tmp_path: Path) -> None:
    app = _create_test_app(tmp_path)

    with TestClient(app) as client:
        owner_headers, alice_headers = _bootstrap_owner_and_alice(client)

        created = client.post(
            "/api/v1/owner/routines",
            headers=owner_headers,
            json={
                "name": "Nhắc họp sáng",
                "kind": "prompt",
                "prompt": "Kiểm tra lịch hôm nay.",
                "schedule_type": "cron",
                "schedule_value": "0 8 * * *",
                "timezone": "Asia/Ho_Chi_Minh",
            },
        )
        assert created.status_code == 201
        rid = created.json()["routine"]["id"]

        calls: list[tuple[str, str, dict[str, Any] | None]] = [
            ("GET", "/api/v1/owner/routines", None),
            (
                "POST",
                "/api/v1/owner/routines",
                {
                    "name": "Unauthorized routine",
                    "prompt": "Hello",
                    "schedule_type": "interval",
                    "schedule_value": "3600",
                },
            ),
            ("PATCH", f"/api/v1/owner/routines/{rid}", {"status": "paused"}),
            ("DELETE", f"/api/v1/owner/routines/{rid}", None),
            ("GET", f"/api/v1/owner/routines/{rid}/logs", None),
            ("POST", f"/api/v1/owner/routines/{rid}/run", {"force_speak": False}),
            ("GET", "/api/v1/owner/morning-digest", None),
            ("PUT", "/api/v1/owner/morning-digest", {"daily_time": "07:30"}),
            ("POST", "/api/v1/owner/morning-digest/run", {"speak": False}),
        ]
        for method, path, payload in calls:
            anon = client.request(method, path, json=payload)
            assert anon.status_code == 401, f"Expected 401 for anon {method} {path}, got {anon.status_code}"
            alice = client.request(method, path, headers=alice_headers, json=payload)
            assert alice.status_code == 403, f"Expected 403 for alice {method} {path}, got {alice.status_code}"


def test_owner_routines_crud_pause_resume_validation_and_receipts(tmp_path: Path) -> None:
    app = _create_test_app(
        tmp_path,
        now_utc=datetime(2026, 12, 21, 1, 0, 0, tzinfo=timezone.utc),
    )

    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)

        # Invalid cron rejected with 400
        bad_cron = client.post(
            "/api/v1/owner/routines",
            headers=owner_headers,
            json={
                "name": "Cron lỗi",
                "prompt": "Kiểm tra",
                "schedule_type": "cron",
                "schedule_value": "99 25 * * *",
            },
        )
        assert bad_cron.status_code == 400

        # Invalid timezone rejected with 400
        bad_tz = client.post(
            "/api/v1/owner/routines",
            headers=owner_headers,
            json={
                "name": "TZ lỗi",
                "prompt": "Kiểm tra",
                "schedule_type": "cron",
                "schedule_value": "0 8 * * *",
                "timezone": "Mars/Olympus",
            },
        )
        assert bad_tz.status_code == 400

        # Create routine for owner & another for alice
        r1_res = client.post(
            "/api/v1/owner/routines",
            headers=owner_headers,
            json={
                "name": "Tóm tắt công việc tối",
                "kind": "prompt",
                "prompt": "Liệt kê việc còn tồn đọng.",
                "schedule_type": "cron",
                "schedule_value": "30 20 * * *",
                "timezone": "Asia/Ho_Chi_Minh",
                "station_id": "living_room",
                "allow_personal_spoken_digest": False,
                "metadata": {"tag": "evening"},
            },
        )
        assert r1_res.status_code == 201
        r1 = r1_res.json()["routine"]
        assert r1["user_id"] == "owner"
        assert r1["status"] == "active"
        assert r1["next_run_at"]
        assert r1["station_id"] == "living_room"

        r2_res = client.post(
            "/api/v1/owner/routines",
            headers=owner_headers,
            json={
                "user_id": "alice",
                "name": "Bản tin sáng Alice",
                "kind": "morning_digest",
                "schedule_type": "cron",
                "schedule_value": "0 7 * * *",
                "timezone": "Asia/Ho_Chi_Minh",
            },
        )
        assert r2_res.status_code == 201
        r2 = r2_res.json()["routine"]

        # List all + filter by user_id and kind
        all_res = client.get("/api/v1/owner/routines", headers=owner_headers)
        assert all_res.status_code == 200
        assert len(all_res.json()["routines"]) == 2
        assert all("latest_run" in item for item in all_res.json()["routines"])

        alice_only = client.get(
            "/api/v1/owner/routines",
            headers=owner_headers,
            params={"user_id": "alice", "kind": "morning_digest"},
        )
        assert alice_only.status_code == 200
        assert [item["id"] for item in alice_only.json()["routines"]] == [r2["id"]]

        # Pause routine -> next_run_at cleared; resume -> recomputed
        paused = client.patch(
            f"/api/v1/owner/routines/{r1['id']}",
            headers=owner_headers,
            json={"status": "paused"},
        )
        assert paused.status_code == 200
        assert paused.json()["routine"]["status"] == "paused"
        assert paused.json()["routine"]["next_run_at"] == ""

        resumed = client.patch(
            f"/api/v1/owner/routines/{r1['id']}",
            headers=owner_headers,
            json={
                "status": "active",
                "name": "Tóm tắt công việc 21h",
                "schedule_value": "0 21 * * *",
                "allow_personal_spoken_digest": True,
                "metadata": {"include_news": True, "news_query": "công nghệ"},
            },
        )
        assert resumed.status_code == 200
        updated = resumed.json()["routine"]
        assert updated["status"] == "active"
        assert updated["name"] == "Tóm tắt công việc 21h"
        assert updated["schedule_value"] == "0 21 * * *"
        assert updated["next_run_at"]
        assert updated["allow_personal_spoken_digest"] is True
        assert updated["metadata"]["include_news"] is True
        assert updated["metadata"]["news_query"] == "công nghệ"

        # Invalid cron on PATCH -> 400
        bad_patch = client.patch(
            f"/api/v1/owner/routines/{r1['id']}",
            headers=owner_headers,
            json={"schedule_value": "bad cron"},
        )
        assert bad_patch.status_code == 400

        # Delete routine + 404 on second delete
        del_res = client.delete(f"/api/v1/owner/routines/{r1['id']}", headers=owner_headers)
        assert del_res.status_code == 200
        assert del_res.json()["status"] == "deleted"
        del_again = client.delete(f"/api/v1/owner/routines/{r1['id']}", headers=owner_headers)
        assert del_again.status_code == 404

        # Verify Ed25519 receipt ledger recorded owner.admin.v1 entries and chain is valid
        rec_res = client.get("/api/v1/owner/receipts", headers=owner_headers).json()
        assert rec_res["verification"]["valid"] is True
        owner_admin_tools = {
            r["tool_name"]
            for r in rec_res["receipts"]
            if r.get("type") == "owner.admin.v1"
        }
        assert "create_scheduled_routine" in owner_admin_tools
        assert "update_scheduled_routine" in owner_admin_tools
        assert "delete_scheduled_routine" in owner_admin_tools


def test_owner_routine_run_now_logs_and_cascade_delete(tmp_path: Path) -> None:
    app = _create_test_app(
        tmp_path,
        reply_text="Báo cáo nhanh: mọi hệ thống đều ổn định.",
        now_utc=datetime(2026, 12, 21, 2, 0, 0, tzinfo=timezone.utc),
    )

    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)

        # Prompt routine with default allow_personal_spoken_digest=False does NOT speak out loud
        created_silent = client.post(
            "/api/v1/owner/routines",
            headers=owner_headers,
            json={
                "name": "Kiểm tra hệ thống riêng tư",
                "kind": "prompt",
                "prompt": "Tóm tắt trạng thái nhanh.",
                "schedule_type": "interval",
                "schedule_value": "3600",
                "timezone": "Asia/Ho_Chi_Minh",
                "station_id": "living_room",
            },
        )
        assert created_silent.status_code == 201
        silent_rid = created_silent.json()["routine"]["id"]
        silent_run = client.post(
            f"/api/v1/owner/routines/{silent_rid}/run",
            headers=owner_headers,
            json={"force_speak": True},
        )
        assert silent_run.status_code == 200
        assert silent_run.json()["playback_queued"] is False
        assert silent_run.json()["run_log"]["spoken_text"] == ""
        assert "mọi hệ thống đều ổn định" in silent_run.json()["run_log"]["full_output"]
        assert client.delete(f"/api/v1/owner/routines/{silent_rid}", headers=owner_headers).status_code == 200

        created = client.post(
            "/api/v1/owner/routines",
            headers=owner_headers,
            json={
                "name": "Kiểm tra hệ thống",
                "kind": "prompt",
                "prompt": "Tóm tắt trạng thái nhanh.",
                "schedule_type": "interval",
                "schedule_value": "3600",
                "timezone": "Asia/Ho_Chi_Minh",
                "station_id": "living_room",
                "allow_personal_spoken_digest": True,
            },
        )
        assert created.status_code == 201
        rid = created.json()["routine"]["id"]

        # Trigger immediate manual run
        run_res = client.post(
            f"/api/v1/owner/routines/{rid}/run",
            headers=owner_headers,
            json={"force_speak": True},
        )
        assert run_res.status_code == 200
        run_body = run_res.json()
        assert run_body["playback_queued"] is True
        run_log = run_body["run_log"]
        assert run_log["status"] == "completed"
        assert run_log["trigger"] == "manual"
        assert "mọi hệ thống đều ổn định" in run_log["full_output"]
        assert "mọi hệ thống đều ổn định" in run_log["spoken_text"]
        assert run_log["started_at"]
        assert run_log["finished_at"]
        assert run_log["error"] == ""

        # Playback queued on VoiceStationHub
        polled, _ = app.state.voice_station_hub.poll_playback("living_room")
        assert len(polled) == 1
        assert "mọi hệ thống đều ổn định" in polled[0]["text"]

        # GET /routines includes latest_run summary and GET /logs returns full log
        listed = client.get("/api/v1/owner/routines", headers=owner_headers).json()["routines"]
        assert len(listed) == 1
        assert listed[0]["latest_run"]["id"] == run_log["id"]
        assert listed[0]["latest_run"]["status"] == "completed"

        logs_res = client.get(f"/api/v1/owner/routines/{rid}/logs", headers=owner_headers)
        assert logs_res.status_code == 200
        logs = logs_res.json()["logs"]
        assert len(logs) == 1
        assert logs[0]["full_output"] == run_log["full_output"]
        assert logs[0]["spoken_text"] == run_log["spoken_text"]

        # Unknown routine returns 404 for logs and run-now
        assert client.get("/api/v1/owner/routines/rt_missing/logs", headers=owner_headers).status_code == 404
        assert client.post("/api/v1/owner/routines/rt_missing/run", headers=owner_headers).status_code == 404

        # Deleting routine cascades logs and removes routine
        assert client.delete(f"/api/v1/owner/routines/{rid}", headers=owner_headers).status_code == 200
        assert client.get(f"/api/v1/owner/routines/{rid}/logs", headers=owner_headers).status_code == 404

        rec_res = client.get("/api/v1/owner/receipts", headers=owner_headers).json()
        assert rec_res["verification"]["valid"] is True
        owner_admin_tools = {
            r["tool_name"]
            for r in rec_res["receipts"]
            if r.get("type") == "owner.admin.v1"
        }
        assert "run_scheduled_routine_now" in owner_admin_tools


def test_owner_morning_digest_upsert_privacy_tts_and_latest_run(tmp_path: Path) -> None:
    def _news_handler(request: httpx.Request) -> httpx.Response:
        if "/search" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Thời tiết miền Bắc mát mẻ cuối tuần",
                            "url": "https://vnexpress.net/thoi-tiet-mien-bac",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    app = _create_test_app(
        tmp_path,
        now_utc=datetime(2026, 12, 21, 0, 15, 0, tzinfo=timezone.utc),
        web_transport=httpx.MockTransport(_news_handler),
    )

    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)

        # Seed an Owner task so we can verify allow_personal_spoken_digest privacy gating
        task_res = client.post(
            "/api/v1/tasks",
            headers=owner_headers,
            json={"title": "Chuẩn bị tài liệu họp sáng", "due_date": "2026-12-21"},
        )
        assert task_res.status_code in (200, 201)

        # Enable web search so SearXNG headline can be fetched when include_news=True
        web_res = client.put(
            "/api/v1/owner/web-policy",
            headers=owner_headers,
            json={"enable_web_search": True, "allowed_web_domains": []},
        )
        assert web_res.status_code == 200

        # 1. Initial GET returns clean unconfigured defaults
        init_res = client.get("/api/v1/owner/morning-digest", headers=owner_headers)
        assert init_res.status_code == 200
        init_body = init_res.json()
        assert init_body["configured"] is False
        assert init_body["allow_personal_spoken_digest"] is False
        assert init_body["latest_run"] is None

        # Ad-hoc run before configuring works without error and respects speak=False
        adhoc = client.post(
            "/api/v1/owner/morning-digest/run",
            headers=owner_headers,
            json={"speak": False},
        )
        assert adhoc.status_code == 200
        adhoc_body = adhoc.json()
        assert adhoc_body["playback_queued"] is False
        assert "Chuẩn bị tài liệu họp sáng" in adhoc_body["full_output"]
        assert "Chuẩn bị tài liệu họp sáng" not in adhoc_body["spoken_text"]
        assert adhoc_body["privacy_scope"] == "shared_room"

        # Invalid daily_time rejected with 400
        bad_time = client.put(
            "/api/v1/owner/morning-digest",
            headers=owner_headers,
            json={"daily_time": "25:99"},
        )
        assert bad_time.status_code == 400

        # 2. Upsert Morning Digest with privacy OFF (default shared_room) + news enabled
        saved_res = client.put(
            "/api/v1/owner/morning-digest",
            headers=owner_headers,
            json={
                "enabled": True,
                "daily_time": "07:15",
                "timezone": "Asia/Ho_Chi_Minh",
                "station_id": "living_room",
                "allow_personal_spoken_digest": False,
                "include_news": True,
                "news_query": "thời tiết Việt Nam",
            },
        )
        assert saved_res.status_code == 200
        saved = saved_res.json()
        assert saved["configured"] is True
        assert saved["enabled"] is True
        assert saved["daily_time"] == "07:15"
        assert saved["schedule_value"] == "15 7 * * *"
        assert saved["station_id"] == "living_room"
        assert saved["allow_personal_spoken_digest"] is False
        assert saved["include_news"] is True
        assert saved["news_query"] == "thời tiết Việt Nam"
        assert saved["next_run_at"]

        # Run now with speak=True -> queues shared_room TTS without personal tasks, includes news
        run_shared = client.post(
            "/api/v1/owner/morning-digest/run",
            headers=owner_headers,
            json={"speak": True},
        )
        assert run_shared.status_code == 200
        rs_body = run_shared.json()
        assert rs_body["playback_queued"] is True
        assert rs_body["station_id"] == "living_room"
        assert rs_body["privacy_scope"] == "shared_room"
        assert "Chuẩn bị tài liệu họp sáng" in rs_body["full_output"]
        assert "Chuẩn bị tài liệu họp sáng" not in rs_body["spoken_text"]
        assert "Thời tiết miền Bắc mát mẻ cuối tuần" in rs_body["spoken_text"]

        polled_shared, _ = app.state.voice_station_hub.poll_playback("living_room")
        assert len(polled_shared) == 1
        assert polled_shared[0]["privacy_scope"] == "shared_room"
        assert "Chuẩn bị tài liệu họp sáng" not in polled_shared[0]["text"]

        # 3. Opt in allow_personal_spoken_digest=True on saved station 'living_room':
        #    (a) Overriding to a DIFFERENT station ('study_room') MUST force shared_room (no personal leak!)
        optin_res = client.put(
            "/api/v1/owner/morning-digest",
            headers=owner_headers,
            json={"allow_personal_spoken_digest": True},
        )
        assert optin_res.status_code == 200
        assert optin_res.json()["allow_personal_spoken_digest"] is True

        run_cross_station = client.post(
            "/api/v1/owner/morning-digest/run",
            headers=owner_headers,
            json={"speak": True, "station_id": "study_room"},
        )
        assert run_cross_station.status_code == 200
        rcs_body = run_cross_station.json()
        assert rcs_body["playback_queued"] is True
        assert rcs_body["station_id"] == "study_room"
        assert rcs_body["privacy_scope"] == "shared_room"
        assert "Chuẩn bị tài liệu họp sáng" not in rcs_body["spoken_text"]

        polled_study, _ = app.state.voice_station_hub.poll_playback("study_room")
        assert len(polled_study) == 1
        assert polled_study[0]["privacy_scope"] == "shared_room"
        assert "Chuẩn bị tài liệu họp sáng" not in polled_study[0]["text"]

        #    (b) Running on the saved opted-in station ('living_room') DOES include personal items
        run_optin = client.post(
            "/api/v1/owner/morning-digest/run",
            headers=owner_headers,
            json={"speak": True, "station_id": "living_room"},
        )
        assert run_optin.status_code == 200
        ro_body = run_optin.json()
        assert ro_body["playback_queued"] is True
        assert ro_body["station_id"] == "living_room"
        assert ro_body["privacy_scope"] == "user_opted_in"
        assert "Chuẩn bị tài liệu họp sáng" in ro_body["spoken_text"]

        polled_living, _ = app.state.voice_station_hub.poll_playback("living_room")
        assert any(
            item["privacy_scope"] == "user_opted_in" and "Chuẩn bị tài liệu họp sáng" in item["text"]
            for item in polled_living
        )

        #    (c) Removed unrequested API overrides are rejected with 422
        assert (
            client.put(
                "/api/v1/owner/morning-digest",
                headers=owner_headers,
                json={"max_news_items": 3},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/owner/morning-digest/run",
                headers=owner_headers,
                json={"speak": False, "allow_personal_spoken_digest": True},
            ).status_code
            == 422
        )

        # 4. GET /morning-digest reflects latest_run text & spoken preview
        latest_get = client.get("/api/v1/owner/morning-digest", headers=owner_headers).json()
        assert latest_get["latest_run"] is not None
        assert "Chuẩn bị tài liệu họp sáng" in latest_get["latest_run"]["full_output"]
        assert "Chuẩn bị tài liệu họp sáng" in latest_get["latest_run"]["spoken_text"]

        # 5. Ed25519 Receipt chain remains valid and recorded admin actions
        rec_res = client.get("/api/v1/owner/receipts", headers=owner_headers).json()
        assert rec_res["verification"]["valid"] is True
        owner_admin_tools = {
            r["tool_name"]
            for r in rec_res["receipts"]
            if r.get("type") == "owner.admin.v1"
        }
        assert "upsert_morning_digest" in owner_admin_tools
        assert "run_morning_digest_now" in owner_admin_tools


def test_owner_console_serves_scheduler_and_morning_digest_ui_contract(tmp_path: Path) -> None:
    app = _create_test_app(tmp_path)

    with TestClient(app) as client:
        html = client.get("/ui/").text
        js = client.get("/ui/app.js").text
        css_resp = client.get("/ui/styles.css")
        assert css_resp.status_code == 200

        # 1. Navigation tab and panel exist
        assert 'data-tab="scheduler"' in html
        assert "Lịch tự động &amp; Morning Digest" in html or "Lịch tự động & Morning Digest" in html
        assert 'id="tab-scheduler"' in html

        # 2. Morning Digest config, privacy toggle, SearXNG news controls, 1-click run & preview
        for control_id in (
            "sched-refresh-btn",
            "sched-stations-datalist",
            "md-settings-form",
            "md-enabled",
            "md-daily-time",
            "md-timezone",
            "md-station-id",
            "md-allow-personal",
            "md-include-news",
            "md-news-query",
            "md-save-btn",
            "md-settings-feedback",
            "md-run-form",
            "md-run-speak",
            "md-run-force-speak",
            "md-run-station",
            "md-run-now-btn",
            "md-run-result",
            "md-latest-full",
            "md-latest-spoken",
            "sched-form-title",
            "sched-create-form",
            "sched-new-name",
            "sched-new-user",
            "sched-new-type",
            "sched-new-value",
            "sched-new-tz",
            "sched-new-station",
            "sched-new-prompt",
            "sched-edit-cancel-btn",
            "sched-routines-tbody",
            "sched-logs-panel",
            "sched-logs-tbody",
        ):
            assert f'id="{control_id}"' in html, f"Missing HTML control: {control_id}"

        assert "Cho phép đọc nội dung cá nhân ra loa" in html
        assert "Lưu cấu hình Morning Digest" in html
        assert "Chạy thử Morning Digest ngay" in html
        assert "SearXNG" in html
        assert "Hủy sửa" in html

        # 3. JS binds all exact scheduler & morning-digest endpoints + custom routine edit flow
        for endpoint in (
            "/api/v1/owner/routines",
            "/api/v1/owner/morning-digest",
            "/api/v1/owner/morning-digest/run",
        ):
            assert endpoint in js, f"Missing API binding in ui/app.js: {endpoint}"
        assert "/logs" in js
        assert "/run" in js
        assert "act-sched-edit" in js
        assert "startEditScheduledRoutine" in js
        assert "resetScheduledRoutineForm" in js
        assert 'method: "PATCH"' in js
        assert "force_speak: forceSpeak" in js

        # 4. XSS-safe rendering for dynamic routine/log fields
        assert re.search(r"escapeHtml\(\s*r\.name\s*\)", js)
        assert re.search(r"escapeHtml\(\s*r\.schedule_value\s*\)", js)
        assert re.search(r"escapeHtml\(\s*log\.full_output", js)
        assert re.search(r"escapeHtml\(\s*log\.spoken_text", js)

        # 5. Zero glossary _Avoid_ terms in #tab-scheduler section
        m = re.search(r'<section id="tab-scheduler".*?</section>', html, flags=re.DOTALL)
        assert m is not None
        sched_section_lower = m.group(0).lower()
        for avoided in (
            "admin ui",
            "admin panel",
            "backoffice",
            "dashboard",
            "background task",
            "cron job",
            "auto-reminder",
            "device schedule",
            "morning alarm",
            "daily broadcast",
            "shared personal readout",
            "smart speaker bot",
            "home brain",
            "push notification",
        ):
            assert avoided not in sched_section_lower, f"Avoided glossary term found: {avoided}"

    # 6. Verify JavaScript syntax with `node --check ui/app.js` if node is installed
    node_bin = shutil.which("node")
    if node_bin:
        ui_js_path = Path(__file__).resolve().parent.parent / "ui" / "app.js"
        proc = subprocess.run(
            [node_bin, "--check", str(ui_js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check ui/app.js failed: {proc.stderr}"


def test_morning_digest_run_api_quiet_hours_empty_station_privacy_and_semaphore(tmp_path: Path) -> None:
    import asyncio

    # 23:30 Asia/Ho_Chi_Minh == 16:30 UTC (inside default Quiet Hours 22:00..07:00)
    app = _create_test_app(
        tmp_path,
        now_utc=datetime(2026, 12, 21, 16, 30, 0, tzinfo=timezone.utc),
    )

    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)
        assert (
            client.post(
                "/api/v1/tasks",
                headers=owner_headers,
                json={"title": "Báo cáo mật quý 4", "due_date": "2026-12-21"},
            ).status_code
            in (200, 201)
        )

        # Configure Morning Digest with empty station_id and allow_personal_spoken_digest=True
        cfg = client.put(
            "/api/v1/owner/morning-digest",
            headers=owner_headers,
            json={
                "enabled": True,
                "daily_time": "07:00",
                "timezone": "Asia/Ho_Chi_Minh",
                "station_id": "",
                "allow_personal_spoken_digest": True,
            },
        )
        assert cfg.status_code == 200

        # 1. Default force_speak=False suppresses spoken playback during Quiet Hours AND empty station forces shared_room
        quiet_res = client.post(
            "/api/v1/owner/morning-digest/run",
            headers=owner_headers,
            json={"speak": True},
        )
        assert quiet_res.status_code == 200
        qbody = quiet_res.json()
        assert qbody["status"] == "suppressed_quiet_hours"
        assert qbody["playback_queued"] is False
        assert qbody["spoken_text"] == ""
        assert qbody["privacy_scope"] == "shared_room"

        # 2. Explicit force_speak=True bypasses Quiet Hours, still forces shared_room because saved station_id is empty!
        forced_res = client.post(
            "/api/v1/owner/morning-digest/run",
            headers=owner_headers,
            json={"speak": True, "force_speak": True, "station_id": "living_room"},
        )
        assert forced_res.status_code == 200
        fbody = forced_res.json()
        assert fbody["status"] == "completed"
        assert fbody["playback_queued"] is True
        assert fbody["privacy_scope"] == "shared_room"
        assert "Báo cáo mật quý 4" not in fbody["spoken_text"]
        polled, _ = app.state.voice_station_hub.poll_playback("living_room")
        assert len(polled) == 1
        assert polled[0]["privacy_scope"] == "shared_room"
        assert "Báo cáo mật quý 4" not in polled[0]["text"]

        # 3. Verify run_ad_hoc_morning_digest acquires RoutineScheduler._exec_semaphore (Semaphore(1))
        scheduler = app.state.routine_scheduler
        composer = app.state.morning_digest_composer
        orig_compose = composer.compose
        in_flight = 0
        max_in_flight = 0

        async def _slow_compose(*args: Any, **kwargs: Any) -> Any:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.05)
            try:
                return await orig_compose(*args, **kwargs)
            finally:
                in_flight -= 1

        composer.compose = _slow_compose  # type: ignore[method-assign]
        try:
            async def _run_concurrent() -> None:
                from app.security.access_policy import Principal

                owner = Principal.from_user_id("owner")
                await asyncio.gather(
                    scheduler.run_ad_hoc_morning_digest(owner, composer=composer, speak=False),
                    scheduler.run_ad_hoc_morning_digest(owner, composer=composer, speak=False),
                )

            asyncio.run(_run_concurrent())
            assert max_in_flight == 1
        finally:
            composer.compose = orig_compose  # type: ignore[method-assign]




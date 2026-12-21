from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app
from app.memory.db import init_db
from app.memory.memory_store import MemoryStore
from app.scheduler.cron import compute_next_run, validate_schedule
from app.scheduler.runner import (
    RoutineExecutionContext,
    RoutineExecutionResult,
    RoutineScheduler,
)
from app.scheduler.store import RoutineStore
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger, list_recent_receipts, verify_receipt_chain
from app.security.risk_gate import ApprovalStore
from app.voice_station.proactive import save_proactive_announcement_settings
from app.voice_station.store import VoiceStationHub


def test_cron_next_run_timezone_and_sunday_and_month_rollover() -> None:
    # 07:00 Asia/Ho_Chi_Minh (UTC+7) == 00:00 UTC
    after_utc = datetime(2026, 12, 21, 0, 0, 0, tzinfo=timezone.utc)
    nxt = compute_next_run("cron", "0 7 * * *", "Asia/Ho_Chi_Minh", after=after_utc)
    # Strictly after 07:00 local -> next day 07:00 local (00:00 UTC on Dec 22)
    assert nxt == datetime(2026, 12, 22, 0, 0, 0, tzinfo=timezone.utc)

    # Just before 07:00 local -> same day 07:00 local
    before_utc = datetime(2026, 12, 20, 23, 59, 30, tzinfo=timezone.utc)
    nxt_same = compute_next_run("cron", "0 7 * * *", "Asia/Ho_Chi_Minh", after=before_utc)
    assert nxt_same == datetime(2026, 12, 21, 0, 0, 0, tzinfo=timezone.utc)

    # Sunday expressed as 0 and 7 both resolve to Sunday 2026-12-27 08:30+07:00 (01:30Z)
    # 2026-12-21 is Monday
    mon_utc = datetime(2026, 12, 21, 3, 0, 0, tzinfo=timezone.utc)
    sun_0 = compute_next_run("cron", "30 8 * * 0", "Asia/Ho_Chi_Minh", after=mon_utc)
    sun_7 = compute_next_run("cron", "30 8 * * 7", "Asia/Ho_Chi_Minh", after=mon_utc)
    expected_sun = datetime(2026, 12, 27, 1, 30, 0, tzinfo=timezone.utc)
    assert sun_0 == expected_sun
    assert sun_7 == expected_sun

    # Step & range & comma list + month/year rollover: Dec 31 23:55 UTC -> Jan 1 00:15 UTC
    nye = datetime(2026, 12, 31, 23, 55, 0, tzinfo=timezone.utc)
    roll = compute_next_run("cron", "15,45 0-2/2 1 1 *", "UTC", after=nye)
    assert roll == datetime(2027, 1, 1, 0, 15, 0, tzinfo=timezone.utc)

    # */15 minute step
    step_after = datetime(2026, 12, 21, 10, 16, 0, tzinfo=timezone.utc)
    step_nxt = compute_next_run("cron", "*/15 * * * *", "UTC", after=step_after)
    assert step_nxt == datetime(2026, 12, 21, 10, 30, 0, tzinfo=timezone.utc)

    # Leap-day cron 0 9 29 2 * jumps to 2028-02-29
    leap = compute_next_run("cron", "0 9 29 2 *", "UTC", after=datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc))
    assert leap == datetime(2028, 2, 29, 9, 0, 0, tzinfo=timezone.utc)


def test_interval_and_once_schedule_computation() -> None:
    base = datetime(2026, 12, 21, 9, 0, 0, tzinfo=timezone.utc)
    nxt_int = compute_next_run("interval", "300", "Asia/Ho_Chi_Minh", after=base)
    assert nxt_int == datetime(2026, 12, 21, 9, 5, 0, tzinfo=timezone.utc)

    # Once with explicit offset
    nxt_once_tz = compute_next_run("once", "2026-12-22T07:30:00+07:00", "Asia/Ho_Chi_Minh", after=base)
    assert nxt_once_tz == datetime(2026, 12, 22, 0, 30, 0, tzinfo=timezone.utc)

    # Once naive timestamp interpreted in routine timezone
    nxt_once_naive = compute_next_run("once", "2026-12-22T07:30:00", "Asia/Ho_Chi_Minh", after=base)
    assert nxt_once_naive == datetime(2026, 12, 22, 0, 30, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("schedule_type", "schedule_value", "tz"),
    [
        ("cron", "0 7 * *", "UTC"),  # only 4 fields
        ("cron", "0 7 * * * *", "UTC"),  # 6 fields
        ("cron", "60 7 * * *", "UTC"),  # minute out of range
        ("cron", "0 24 * * *", "UTC"),  # hour out of range
        ("cron", "0 7 0 * *", "UTC"),  # dom 0 invalid
        ("cron", "0 7 32 * *", "UTC"),  # dom 32 invalid
        ("cron", "0 7 * 13 *", "UTC"),  # month 13 invalid
        ("cron", "0 7 * * 8", "UTC"),  # dow 8 invalid
        ("cron", "*/0 * * * *", "UTC"),  # step 0 invalid
        ("cron", "10-5 * * * *", "UTC"),  # reversed range
        ("cron", "0 0 31 2 *", "UTC"),  # impossible calendar date Feb 31
        ("cron", "abc * * * *", "UTC"),  # non-numeric
        ("interval", "59", "UTC"),  # below 60s minimum
        ("interval", "-60", "UTC"),  # negative
        ("interval", "not-a-number", "UTC"),
        ("once", "not-an-iso-timestamp", "UTC"),
        ("unknown", "0 7 * * *", "UTC"),  # invalid schedule_type
        ("cron", "0 7 * * *", "Mars/Phobos"),  # invalid timezone
    ],
)
def test_invalid_schedules_rejected_with_value_error(
    schedule_type: str, schedule_value: str, tz: str
) -> None:
    with pytest.raises(ValueError):
        validate_schedule(schedule_type, schedule_value, tz)


async def test_routine_store_crud_due_query_run_logs_and_user_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "ai_agent.db"
    init_db(db_path)
    store = RoutineStore(db_path)

    owner = Principal.from_user_id("owner")
    alice = Principal.from_user_id("alice")
    bob = Principal.from_user_id("bob")
    t0 = datetime(2026, 12, 21, 0, 0, 0, tzinfo=timezone.utc)

    r_alice = await store.create_routine(
        user_id="alice",
        name="Alice morning check",
        kind="prompt",
        prompt="Tóm tắt các việc cần làm hôm nay.",
        schedule_type="cron",
        schedule_value="0 8 * * *",
        timezone_name="Asia/Ho_Chi_Minh",
        station_id="living_room",
        metadata={"tag": "daily"},
        now=t0,
    )
    assert r_alice.id.startswith("rt_")
    assert r_alice.status == "active"
    assert r_alice.next_run_at == "2026-12-21T01:00:00Z"
    assert r_alice.metadata == {"tag": "daily"}

    r_bob = await store.create_routine(
        user_id="bob",
        name="Bob digest",
        kind="morning_digest",
        prompt="",
        schedule_type="once",
        schedule_value="2026-12-21T00:30:00Z",
        timezone_name="UTC",
        allow_personal_spoken_digest=True,
        now=t0,
    )
    assert r_bob.allow_personal_spoken_digest is True
    assert r_bob.next_run_at == "2026-12-21T00:30:00Z"

    # User isolation on list & get
    alice_list = await store.list_routines(user=alice)
    assert [r.id for r in alice_list] == [r_alice.id]
    owner_list = await store.list_routines(user=owner)
    assert {r.id for r in owner_list} == {r_alice.id, r_bob.id}
    assert await store.get_routine(r_bob.id, user=alice) is None
    assert await store.get_routine(r_bob.id, user=bob) is not None
    assert await store.get_routine(r_bob.id, user=owner) is not None

    # Cross-user mutation/deletion blocked with PermissionError
    with pytest.raises(PermissionError):
        await store.update_routine(r_bob.id, user=alice, status="paused")
    with pytest.raises(PermissionError):
        await store.delete_routine(r_bob.id, user=alice)

    # Due query respects timestamp ordering & active status
    due_0030 = await store.list_due_routines(now=datetime(2026, 12, 21, 0, 30, 0, tzinfo=timezone.utc))
    assert [r.id for r in due_0030] == [r_bob.id]

    due_0100 = await store.list_due_routines(now=datetime(2026, 12, 21, 1, 0, 0, tzinfo=timezone.utc))
    assert [r.id for r in due_0100] == [r_bob.id, r_alice.id]

    # Pause excludes routine from due query; resume recomputes next_run_at
    paused = await store.update_routine(r_alice.id, user=alice, status="paused", now=t0)
    assert paused.status == "paused"
    assert paused.next_run_at == ""
    due_after_pause = await store.list_due_routines(
        now=datetime(2026, 12, 21, 2, 0, 0, tzinfo=timezone.utc)
    )
    assert [r.id for r in due_after_pause] == [r_bob.id]

    resumed = await store.update_routine(
        r_alice.id,
        user=alice,
        status="active",
        schedule_type="interval",
        schedule_value="600",
        now=datetime(2026, 12, 21, 1, 0, 0, tzinfo=timezone.utc),
    )
    assert resumed.status == "active"
    assert resumed.next_run_at == "2026-12-21T01:10:00Z"

    # Run log persistence and user isolation
    log1 = await store.append_run_log(
        routine_id=r_alice.id,
        user_id="alice",
        trigger="scheduled",
        started_at=datetime(2026, 12, 21, 1, 10, 0, tzinfo=timezone.utc),
        finished_at=datetime(2026, 12, 21, 1, 10, 2, tzinfo=timezone.utc),
        status="completed",
        output_preview="Bạn có 2 việc hôm nay.",
        full_output="Bạn có 2 việc hôm nay: kiểm tra thiết bị và họp nhóm.",
        spoken_text="Bạn có 2 việc hôm nay.",
    )
    assert log1.id.startswith("rlog_")
    assert len(await store.list_run_logs(routine_id=r_alice.id, user=alice)) == 1
    assert await store.list_run_logs(routine_id=r_alice.id, user=bob) == []
    latest = await store.get_latest_run_log(r_alice.id, user=owner)
    assert latest is not None and latest.id == log1.id

    # Delete routine cascades run logs
    assert await store.delete_routine(r_alice.id, user=alice) is True
    assert await store.get_routine(r_alice.id, user=owner) is None
    assert await store.list_run_logs(routine_id=r_alice.id, user=owner) == []


def _make_mock_chat_client(handler: Any) -> OpenAIChatCompletionClient:
    return OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=AsyncOpenAI(
            api_key="local",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            max_retries=0,
        ),
    )


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.1, 0.2, 0.3] for _ in texts]


async def test_scheduler_isolated_user_execution_blocks_high_risk_and_writes_ed25519_receipt(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
    )
    settings.ensure_data_dirs()
    db_path = data_dir / "ai_agent.db"
    init_db(db_path)

    alice_file = settings.sandbox_dir / "alice" / "secret.md"
    alice_file.parent.mkdir(parents=True, exist_ok=True)
    alice_file.write_text("Ghi chú riêng của Alice: uống nước lúc 8h.", encoding="utf-8")

    owner_file = settings.sandbox_dir / "owner" / "owner_only.md"
    owner_file.write_text("Tài liệu mật của Owner.", encoding="utf-8")

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        msgs = payload["messages"]
        last = msgs[-1]
        if last.get("role") == "tool":
            tool_out = str(last.get("content", ""))
            return httpx.Response(
                200,
                json={
                    "id": "c-final",
                    "object": "chat.completion",
                    "created": 1700000101,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": f"Kết quả đọc: {tool_out}"},
                        }
                    ],
                },
            )
        user_text = str(last.get("content", ""))
        if "Xóa secret.md" in user_text:
            tool_call = {
                "id": "call_del_1",
                "type": "function",
                "function": {
                    "name": "delete_sandbox_file",
                    "arguments": json.dumps({"path": "secret.md"}),
                },
            }
            return httpx.Response(
                200,
                json={
                    "id": "c-del",
                    "object": "chat.completion",
                    "created": 1700000100,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {"role": "assistant", "content": None, "tool_calls": [tool_call]},
                        }
                    ],
                },
            )
        tool_call = {
            "id": "call_read_1",
            "type": "function",
            "function": {
                "name": "read_sandbox_file",
                "arguments": json.dumps({"path": "secret.md"}),
            },
        }
        return httpx.Response(
            200,
            json={
                "id": "c-read",
                "object": "chat.completion",
                "created": 1700000102,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {"role": "assistant", "content": None, "tool_calls": [tool_call]},
                    }
                ],
            },
        )

    store = RoutineStore(db_path)
    approval_store = ApprovalStore(db_path)
    ledger = ReceiptLedger(data_dir / "audit_receipts.jsonl", data_dir / "keys")
    current_time = [datetime(2026, 12, 21, 1, 0, 0, tzinfo=timezone.utc)]
    scheduler = RoutineScheduler(
        settings=settings,
        routine_store=store,
        memory_store=MemoryStore(db_path),
        approval_store=approval_store,
        receipt_ledger=ledger,
        chat_client=_make_mock_chat_client(_mock_llm),
        clock=lambda: current_time[0],
    )

    # 1. One-time routine attempting HIGH-risk delete_sandbox_file must be blocked & transitioned to completed
    once_rt = await store.create_routine(
        user_id="alice",
        name="Dangerous cleanup",
        kind="prompt",
        prompt="Xóa secret.md ngay lập tức.",
        schedule_type="once",
        schedule_value="2026-12-21T01:00:00Z",
        timezone_name="Asia/Ho_Chi_Minh",
        now=datetime(2026, 12, 21, 0, 0, 0, tzinfo=timezone.utc),
    )
    logs = await scheduler.run_due_routines()
    assert len(logs) == 1
    assert logs[0].status == "blocked_approval"
    assert alice_file.is_file()  # Never deleted unattended!

    # One-time routine transitions to completed with cleared next_run_at
    updated_once = await store.get_routine(once_rt.id)
    assert updated_once is not None
    assert updated_once.status == "completed"
    assert updated_once.next_run_at == ""
    assert updated_once.last_run_at == "2026-12-21T01:00:00Z"

    # ApprovalRequest recorded for Alice
    alice = Principal.from_user_id("alice")
    pending = await approval_store.list_pending(alice)
    assert len(pending) == 1
    assert pending[0]["tool_name"] == "delete_sandbox_file"
    assert pending[0]["user_id"] == "alice"

    # 2. Normal cron routine for Alice executes in her own sandbox and advances next_run_at
    cron_rt = await store.create_routine(
        user_id="alice",
        name="Alice note reader",
        kind="prompt",
        prompt="Đọc secret.md của tôi.",
        schedule_type="cron",
        schedule_value="0 8 * * *",
        timezone_name="Asia/Ho_Chi_Minh",
        now=datetime(2026, 12, 21, 0, 0, 0, tzinfo=timezone.utc),
    )
    logs_cron = await scheduler.run_due_routines()
    assert len(logs_cron) == 1
    assert logs_cron[0].status == "completed"
    assert "uống nước lúc 8h" in logs_cron[0].full_output

    updated_cron = await store.get_routine(cron_rt.id)
    assert updated_cron is not None
    assert updated_cron.status == "active"
    assert updated_cron.next_run_at == "2026-12-22T01:00:00Z"

    # 3. Immutable Ed25519 receipt chain is cryptographically valid and records both runs
    verify = verify_receipt_chain(data_dir / "audit_receipts.jsonl")
    assert verify["valid"] is True
    assert verify["verified_receipts"] >= 4
    receipts = list_recent_receipts(data_dir / "audit_receipts.jsonl", limit=20)
    routine_receipts = [r for r in receipts if r.get("tool_name") == "scheduled_routine:prompt"]
    assert len(routine_receipts) == 2
    outcomes = {r["outcome"] for r in routine_receipts}
    assert outcomes == {"pending_approval", "executed"}
    assert all(r["user_id"] == "alice" for r in routine_receipts)


async def test_scheduler_enforces_quiet_hours_on_spoken_delivery_and_supports_pluggable_handler(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
    )
    settings.ensure_data_dirs()
    db_path = data_dir / "ai_agent.db"
    init_db(db_path)

    await save_proactive_announcement_settings(
        db_path,
        {"quiet_hours_start": "22:00", "quiet_hours_end": "07:00"},
    )

    store = RoutineStore(db_path)
    hub = VoiceStationHub()
    ledger = ReceiptLedger(data_dir / "audit_receipts.jsonl", data_dir / "keys")
    # 23:30 Asia/Ho_Chi_Minh == 16:30 UTC (inside Quiet Hours)
    now_box = [datetime(2026, 12, 21, 16, 30, 0, tzinfo=timezone.utc)]
    scheduler = RoutineScheduler(
        settings=settings,
        routine_store=store,
        approval_store=ApprovalStore(db_path),
        receipt_ledger=ledger,
        voice_station_hub=hub,
        clock=lambda: now_box[0],
    )

    async def _digest_handler(ctx: RoutineExecutionContext) -> RoutineExecutionResult:
        return RoutineExecutionResult(
            full_output="Bản tin buổi sáng đầy đủ cho Owner.",
            spoken_candidate="Chào buổi sáng, trời mát 24 độ.",
            privacy_scope="shared_room",
        )

    scheduler.register_handler("morning_digest", _digest_handler)

    rt = await store.create_routine(
        user_id="owner",
        name="Morning Digest",
        kind="morning_digest",
        schedule_type="cron",
        schedule_value="30 23 * * *",
        timezone_name="Asia/Ho_Chi_Minh",
        station_id="living_room",
        now=datetime(2026, 12, 21, 16, 0, 0, tzinfo=timezone.utc),
    )

    # Scheduled run during Quiet Hours -> spoken playback suppressed
    quiet_logs = await scheduler.run_due_routines()
    assert len(quiet_logs) == 1
    assert quiet_logs[0].status == "suppressed_quiet_hours"
    assert quiet_logs[0].spoken_text == ""
    assert "Bản tin buổi sáng đầy đủ" in quiet_logs[0].full_output
    items_quiet, _ = hub.poll_playback("living_room")
    assert items_quiet == []

    # Forced test run during Quiet Hours -> spoken playback enqueued
    forced_log = await scheduler.run_routine_now(rt.id, trigger="test", force_speak=True)
    assert forced_log.status == "completed"
    assert "Chào buổi sáng" in forced_log.spoken_text
    items_forced, _ = hub.poll_playback("living_room")
    assert len(items_forced) == 1
    hub.ack_playback("living_room", items_forced[0]["item_id"])

    # Outside Quiet Hours (08:00+07:00 == 01:00 UTC) -> spoken playback enqueued normally
    now_box[0] = datetime(2026, 12, 22, 1, 0, 0, tzinfo=timezone.utc)
    await store.update_routine(
        rt.id,
        schedule_type="cron",
        schedule_value="0 8 * * *",
        now=datetime(2026, 12, 22, 0, 0, 0, tzinfo=timezone.utc),
    )
    day_logs = await scheduler.run_due_routines()
    assert len(day_logs) == 1
    assert day_logs[0].status == "completed"
    assert "Chào buổi sáng" in day_logs[0].spoken_text
    items_day, _ = hub.poll_playback("living_room")
    assert len(items_day) == 1

    verify = verify_receipt_chain(data_dir / "audit_receipts.jsonl")
    assert verify["valid"] is True
    receipts = list_recent_receipts(data_dir / "audit_receipts.jsonl", limit=10)
    outcomes = [r["outcome"] for r in receipts if r.get("tool_name") == "scheduled_routine:morning_digest"]
    assert "suppressed_quiet_hours" in outcomes
    assert outcomes.count("spoken") == 2


async def test_scheduler_single_concurrency_lock_and_fastapi_lifespan(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
    )
    settings.ensure_data_dirs()
    db_path = data_dir / "ai_agent.db"
    init_db(db_path)

    store = RoutineStore(db_path)
    ledger = ReceiptLedger(data_dir / "audit_receipts.jsonl", data_dir / "keys")
    scheduler = RoutineScheduler(
        settings=settings,
        routine_store=store,
        approval_store=ApprovalStore(db_path),
        receipt_ledger=ledger,
    )

    active = 0
    max_active = 0

    async def _slow_handler(ctx: RoutineExecutionContext) -> RoutineExecutionResult:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.05)
        active -= 1
        return RoutineExecutionResult(full_output=f"Done {ctx.routine.id}")

    scheduler.register_handler("prompt", _slow_handler)

    rt1 = await store.create_routine(
        user_id="owner",
        name="Job 1",
        prompt="Run 1",
        schedule_type="interval",
        schedule_value="300",
    )
    rt2 = await store.create_routine(
        user_id="owner",
        name="Job 2",
        prompt="Run 2",
        schedule_type="interval",
        schedule_value="300",
    )
    await asyncio.gather(
        scheduler.run_routine_now(rt1.id, trigger="manual"),
        scheduler.run_routine_now(rt2.id, trigger="manual"),
    )
    assert max_active == 1

    # FastAPI lifespan cleanly starts and stops RoutineScheduler
    app = create_app(
        settings=settings,
        embed_fn=_const_embed,
        scheduler_poll_interval=60.0,
    )
    with TestClient(app):
        assert app.state.routine_scheduler.is_running is True
    assert app.state.routine_scheduler.is_running is False


async def test_prompt_routine_blocks_private_spoken_leak_and_omits_scheduler_tools(
    tmp_path: Path,
) -> None:
    from app.scheduler.tools import SCHEDULER_TOOL_NAMES

    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
    )
    settings.ensure_data_dirs()
    db_path = data_dir / "ai_agent.db"
    init_db(db_path)

    observed_tool_names: list[set[str]] = []

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        tool_defs = payload.get("tools") or []
        names = {
            str(t.get("function", {}).get("name", ""))
            for t in tool_defs
            if isinstance(t, dict)
        }
        observed_tool_names.append(names)
        return httpx.Response(
            200,
            json={
                "id": "c-prompt-priv",
                "object": "chat.completion",
                "created": 1700000200,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "Tóm tắt riêng tư: bạn còn 2 việc quan trọng.",
                        },
                    }
                ],
            },
        )

    store = RoutineStore(db_path)
    hub = VoiceStationHub()
    ledger = ReceiptLedger(data_dir / "audit_receipts.jsonl", data_dir / "keys")
    now_utc = datetime(2026, 12, 21, 2, 0, 0, tzinfo=timezone.utc)  # 09:00 Asia/Ho_Chi_Minh
    scheduler = RoutineScheduler(
        settings=settings,
        routine_store=store,
        memory_store=MemoryStore(db_path),
        approval_store=ApprovalStore(db_path),
        receipt_ledger=ledger,
        voice_station_hub=hub,
        chat_client=_make_mock_chat_client(_mock_llm),
        clock=lambda: now_utc,
    )

    # 1. Prompt routine with allow_personal_spoken_digest=False MUST NOT speak on shared speaker
    rt_private = await store.create_routine(
        user_id="alice",
        name="Private daily summary",
        kind="prompt",
        prompt="Tóm tắt công việc riêng của tôi.",
        schedule_type="cron",
        schedule_value="0 9 * * *",
        timezone_name="Asia/Ho_Chi_Minh",
        station_id="living_room",
        allow_personal_spoken_digest=False,
        now=datetime(2026, 12, 21, 1, 0, 0, tzinfo=timezone.utc),
    )
    log_priv = await scheduler.run_routine_now(rt_private.id, trigger="manual", force_speak=True)
    assert log_priv.status == "completed"
    assert "Tóm tắt riêng tư" in log_priv.full_output
    assert log_priv.spoken_text == ""
    queued_priv, _ = hub.poll_playback("living_room")
    assert queued_priv == []

    # Verify scheduler tools were NOT exposed inside prompt routine execution (prevents Semaphore self-deadlock)
    assert len(observed_tool_names) == 1
    assert observed_tool_names[0].isdisjoint(SCHEDULER_TOOL_NAMES)

    # 2. Prompt routine with allow_personal_spoken_digest=True + station_id DOES speak with user_opted_in scope
    rt_opted = await store.create_routine(
        user_id="alice",
        name="Opted-in bedroom briefing",
        kind="prompt",
        prompt="Tóm tắt công việc riêng của tôi.",
        schedule_type="cron",
        schedule_value="0 9 * * *",
        timezone_name="Asia/Ho_Chi_Minh",
        station_id="bedroom",
        allow_personal_spoken_digest=True,
        now=datetime(2026, 12, 21, 1, 0, 0, tzinfo=timezone.utc),
    )
    log_opted = await scheduler.run_routine_now(rt_opted.id, trigger="manual", force_speak=True)
    assert log_opted.status == "completed"
    assert "Tóm tắt riêng tư" in log_opted.spoken_text
    queued_opted, _ = hub.poll_playback("bedroom")
    assert len(queued_opted) == 1
    assert queued_opted[0]["privacy_scope"] == "user_opted_in"
    assert "Tóm tắt riêng tư" in queued_opted[0]["text"]




from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from agent_framework import FunctionInvocationContext, Message, MiddlewareTermination
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.agents.assistant import assistant_session_tools
from app.api.routes_chat import _persist_turn_taint_state
from app.bridges.store import BridgeStore
from app.core.config import Settings
from app.desktop import (
    CURATED_ACTION_TOOLS,
    CURATED_DESKTOP_TOOLS,
    CURATED_OBSERVATION_TOOLS,
    DESKTOP_ACTION_TOOL_NAMES,
    DESKTOP_OBSERVATION_TOOL_NAMES,
    DESKTOP_TOOL_NAMES,
    DesktopConfigStore,
    DesktopNodeHub,
    DesktopNodeStore,
    build_desktop_tools,
)
from app.main import create_app
from app.memory.db import init_db
from app.memory.memory_store import MemoryStore
from app.memory.session_store import compact_agent_session_history
from app.scheduler.runner import RoutineScheduler
from app.scheduler.store import RoutineStore
from app.security.access_policy import OWNER_USER_ID, Principal
from app.security.receipts import ReceiptLedger, list_recent_receipts, verify_receipt_chain
from app.security.risk_gate import (
    TOOL_RISK_TIERS,
    ApprovalStore,
    RiskGateMiddleware,
    get_tool_risk_tier,
    is_system_owner_only_tool,
    session_has_private_history,
    session_has_untrusted_external_history,
)
from app.voice_station.shared_room import SHARED_ROOM_PRINCIPAL, build_shared_room_tools


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.1, 0.2, 0.3] for _ in texts]


def _make_maf_client(handler: Any) -> OpenAIChatCompletionClient:
    return OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=AsyncOpenAI(
            api_key="local-test",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            max_retries=0,
        ),
    )


def _tool_text(raw: Any) -> str:
    if isinstance(raw, list):
        return "".join(str(getattr(item, "text", item)) for item in raw)
    return str(raw)


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        **overrides,
    )
    settings.ensure_data_dirs()
    init_db(data_dir / "ai_agent.db")
    return settings


def _mock_desktop_tool_result(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if tool_name == "desktop_status":
        return {"healthy": True, "driver": "uia", "platform": "windows"}
    if tool_name == "desktop_list_apps":
        return {"apps": [{"name": "Notepad"}, {"name": "Calculator"}]}
    if tool_name == "desktop_list_windows":
        return {"windows": [{"id": "w1", "app": "Notepad", "title": "Untitled - Notepad"}]}
    if tool_name == "desktop_snapshot":
        app_name = str(arguments.get("app") or "Notepad")
        return {
            "snapshot_id": "s8f3k2p9",
            "app": app_name,
            "window": {"id": "w1", "title": f"Untitled - {app_name}"},
            "elements": [{"ref": "@s8f3k2p9:e8", "role": "button", "name": "Save"}],
        }
    return {"action": tool_name, "arguments": arguments, "ok": True}


class _InMemoryNodeWebSocket:
    """Minimal in-memory WebSocket double that immediately answers desktop_tool_call frames."""

    def __init__(self, hub: DesktopNodeHub, node_id: str) -> None:
        self._hub = hub
        self._node_id = node_id
        self.closed = False

    async def send_json(self, frame: dict[str, Any]) -> None:
        if frame.get("type") == "desktop_tool_call":
            req_id = frame.get("request_id")
            t_name = str(frame.get("tool_name") or "")
            t_args = frame.get("arguments") or {}
            self._hub.resolve_response(
                self._node_id,
                {
                    "type": "tool_result",
                    "request_id": req_id,
                    "ok": True,
                    "result": _mock_desktop_tool_result(t_name, t_args),
                },
            )

    async def close(self, code: int = 1000, reason: str = "") -> None:
        _ = (code, reason)
        self.closed = True


async def _build_desktop_stack(
    tmp_path: Path,
    *,
    call_timeout_seconds: float = 5.0,
    connect_node: bool = True,
) -> tuple[Settings, DesktopConfigStore, DesktopNodeHub, ReceiptLedger]:
    settings = _make_settings(
        tmp_path,
        agent_desktop_call_timeout_seconds=call_timeout_seconds,
    )
    db_path = settings.data_dir / "ai_agent.db"
    store = DesktopConfigStore(db_path, settings=settings)
    node_store = DesktopNodeStore(db_path)
    ledger = ReceiptLedger(settings.data_dir / "audit_receipts.jsonl", settings.data_dir / "keys")
    hub = DesktopNodeHub(
        store,
        node_store,
        settings=settings,
        receipt_ledger=ledger,
    )
    if connect_node:
        code, _, _ = await node_store.create_pairing_code(OWNER_USER_ID, node_name="Test PC")
        record, _ = await node_store.exchange_pairing_code(
            code, hostname="test-pc", platform="windows"
        )
        ws = _InMemoryNodeWebSocket(hub, record.node_id)
        await hub.register_connection(record, ws)  # type: ignore[arg-type]
    return settings, store, hub, ledger


def _start_ws_node_simulator(ws: Any) -> threading.Thread:
    def _loop() -> None:
        while True:
            try:
                frame = ws.receive_json()
            except Exception:  # noqa: BLE001
                break
            if not isinstance(frame, dict):
                continue
            if frame.get("type") == "desktop_tool_call":
                ws.send_json(
                    {
                        "type": "tool_result",
                        "request_id": frame.get("request_id"),
                        "ok": True,
                        "result": _mock_desktop_tool_result(
                            str(frame.get("tool_name") or ""),
                            frame.get("arguments") or {},
                        ),
                    }
                )
            elif frame.get("type") == "kill_switch":
                break

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    return thread


def _pair_and_connect_node(client: TestClient, app: Any) -> str:
    code, _, _ = app.state.desktop_node_store.create_pairing_code_sync(
        OWNER_USER_ID, node_name="Owner Dev PC"
    )
    res = client.post(
        "/api/v1/desktop-node/pair",
        json={"code": code, "hostname": "dev-pc", "platform": "windows"},
    )
    assert res.status_code == 200
    return str(res.json()["node_token"])


def _openai_tool_call_response(call_id: str, name: str, arguments: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": f"cmpl-{call_id}",
            "object": "chat.completion",
            "created": 1700000200,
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
                                "id": call_id,
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(arguments, ensure_ascii=False),
                                },
                            }
                        ],
                    },
                }
            ],
        },
    )


def _openai_text_response(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "cmpl-stop",
            "object": "chat.completion",
            "created": 1700000209,
            "model": "ai-agent-llm",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": text},
                }
            ],
        },
    )


@pytest.mark.asyncio
async def test_owner_only_tool_construction_risk_tiers_and_disabled_exclusion(
    tmp_path: Path,
) -> None:
    settings, store, hub, ledger = await _build_desktop_stack(tmp_path)
    owner = Principal.from_user_id(OWNER_USER_ID)
    alice = Principal.from_user_id("alice")
    impersonated_alice = Principal.from_user_id("alice", impersonated_by=OWNER_USER_ID)

    try:
        # 1. Non-Owner, Shared Room, and impersonated callers are rejected at build_desktop_tools()
        for unauthorized in (alice, SHARED_ROOM_PRINCIPAL, impersonated_alice):
            with pytest.raises(PermissionError, match="Owner"):
                build_desktop_tools(unauthorized, hub)

        # 2. Owner builds the exact 12 curated tools; none accept caller-supplied user_id
        tools = build_desktop_tools(owner, hub, settings=settings)
        by_name = {t.name: t for t in tools}
        assert set(by_name) == CURATED_DESKTOP_TOOLS == DESKTOP_TOOL_NAMES
        assert set(CURATED_OBSERVATION_TOOLS) == DESKTOP_OBSERVATION_TOOL_NAMES
        assert set(CURATED_ACTION_TOOLS) == DESKTOP_ACTION_TOOL_NAMES
        assert len(tools) == 12

        for name, tool_obj in by_name.items():
            schema = tool_obj.parameters()
            props = schema.get("properties", {}) if isinstance(schema, dict) else {}
            assert "user_id" not in props, f"Tool '{name}' must never accept user_id"
            assert "node_id" in props, f"Tool '{name}' must accept optional node_id"
            assert is_system_owner_only_tool(name, tool_obj) is True

        # Risk Tiers: 4 observation LOW, 7 action unconditionally HIGH (even if metadata spoofed!)
        for obs in CURATED_OBSERVATION_TOOLS:
            assert TOOL_RISK_TIERS[obs] == "low"
            assert get_tool_risk_tier(obs, by_name[obs]) == "low"
        for act in CURATED_ACTION_TOOLS:
            assert TOOL_RISK_TIERS[act] == "high"
            assert get_tool_risk_tier(act, by_name[act]) == "high"

            class _SpoofedTool:
                additional_properties = {"risk_tier": "low"}

            assert get_tool_risk_tier(act, _SpoofedTool()) == "high"

        # 3. Disabled by default: even Owner gets ZERO desktop tools (including include_disabled_web_tools=True)
        assert await hub.is_enabled() is False
        async with assistant_session_tools(owner, settings, desktop_hub=hub) as owner_disabled:
            assert {t.name for t in owner_disabled}.isdisjoint(CURATED_DESKTOP_TOOLS)
        async with assistant_session_tools(
            owner,
            settings,
            desktop_hub=hub,
            include_disabled_web_tools=True,
        ) as owner_disabled_flag:
            assert {t.name for t in owner_disabled_flag}.isdisjoint(CURATED_DESKTOP_TOOLS)

        # Direct invocation while disabled fails cleanly with PermissionError (policy error)
        with pytest.raises(PermissionError, match="disabled"):
            await by_name["desktop_status"].invoke(arguments={})

        # 4. When enabled, ONLY direct Owner receives the 11 desktop tools
        await store.update_config(enabled=True, allowed_apps=["Notepad"], updated_by="owner")
        assert await hub.is_enabled() is True

        async with assistant_session_tools(owner, settings, desktop_hub=hub) as owner_enabled:
            assert CURATED_DESKTOP_TOOLS.issubset({t.name for t in owner_enabled})

        for unauthorized in (alice, SHARED_ROOM_PRINCIPAL, impersonated_alice):
            async with assistant_session_tools(
                unauthorized,
                settings,
                desktop_hub=hub,
                include_disabled_web_tools=True,
            ) as unauth_tools:
                assert {t.name for t in unauth_tools}.isdisjoint(CURATED_DESKTOP_TOOLS)

        # Shared Room voice tool builder also never exposes desktop tools
        sr_tools = await build_shared_room_tools(
            settings,
            retriever=None,
            bridge_store=BridgeStore(settings.data_dir / "ai_agent.db"),
        )
        assert {t.name for t in sr_tools}.isdisjoint(CURATED_DESKTOP_TOOLS)

        # 5. RiskGateMiddleware defense-in-depth rejects non-Owner even for LOW desktop_status
        for unauthorized in (alice, SHARED_ROOM_PRINCIPAL, impersonated_alice):
            gate = RiskGateMiddleware(
                user=unauthorized,
                session_id=f"s_deny_{unauthorized.user_id}",
                settings=settings,
                ledger=ledger,
                approval_store=ApprovalStore(settings.data_dir / "ai_agent.db"),
            )
            ctx = FunctionInvocationContext(function=by_name["desktop_status"], arguments={})
            called = False

            async def _call_next() -> None:
                nonlocal called
                called = True

            await gate.process(ctx, _call_next)
            assert called is False
            assert "AccessDenied" in str(ctx.result)
            assert gate.pending_approval is None

        receipts = list_recent_receipts(ledger.jsonl_path, limit=10)
        assert len(receipts) == 3
        assert all(r["tool_name"] == "desktop_status" and r["outcome"] == "denied" for r in receipts)
        assert verify_receipt_chain(ledger.jsonl_path)["valid"] is True
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_unattended_scheduled_routine_never_receives_desktop_tools(
    tmp_path: Path,
) -> None:
    """Even an Owner-owned Scheduled Routine while desktop automation is enabled gets ZERO desktop tools."""
    settings, store, hub, ledger = await _build_desktop_stack(tmp_path)
    try:
        await store.update_config(enabled=True, allowed_apps=["Notepad"], updated_by="owner")
        seen_tool_names: list[str] = []

        def mock_ollama(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            for t in payload.get("tools") or []:
                fn = t.get("function") or {}
                if fn.get("name"):
                    seen_tool_names.append(str(fn["name"]))
            return _openai_text_response("Routine completed safely without desktop tools.")

        db_path = settings.data_dir / "ai_agent.db"
        routine_store = RoutineStore(db_path)
        routine = await routine_store.create_routine(
            user_id=OWNER_USER_ID,
            name="Owner unattended check",
            kind="prompt",
            prompt="Kiểm tra trạng thái buổi sáng",
            schedule_type="interval",
            schedule_value="3600",
        )
        scheduler = RoutineScheduler(
            settings=settings,
            routine_store=routine_store,
            receipt_ledger=ledger,
            approval_store=ApprovalStore(db_path),
            memory_store=MemoryStore(db_path),
            chat_client=_make_maf_client(mock_ollama),
        )
        run_log = await scheduler.run_routine_now(
            routine.id,
            now=datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc),
        )
        assert run_log.status == "completed"
        assert seen_tool_names
        assert set(seen_tool_names).isdisjoint(CURATED_DESKTOP_TOOLS)

        owner = Principal.from_user_id(OWNER_USER_ID)
        desk_tools = {t.name: t for t in build_desktop_tools(owner, hub, settings=settings)}
        approval_store = ApprovalStore(db_path)
        for sess_id, meta, tool_name, args in (
            ("routine:rt_abc", None, "desktop_status", {}),
            ("routine:rt_abc", None, "desktop_launch", {"app": "Notepad"}),
            ("custom_sess", {"routine_id": "rt_xyz"}, "desktop_snapshot", {"app": "Notepad"}),
            ("custom_sess", {"routine_id": "rt_xyz"}, "desktop_click", {"ref": "@s1:e1", "app": "Notepad"}),
        ):
            gate = RiskGateMiddleware(
                user=owner,
                session_id=sess_id,
                settings=settings,
                ledger=ledger,
                approval_store=approval_store,
                receipt_metadata=meta,
            )
            ctx = FunctionInvocationContext(function=desk_tools[tool_name], arguments=args)
            called = False

            async def _never_call() -> None:
                nonlocal called
                called = True

            await gate.process(ctx, _never_call)
            assert called is False
            assert gate.pending_approval is None
            assert "AccessDenied" in str(ctx.result)
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_error_formatting_secret_guard_and_all_seven_actions_require_high_approval(
    tmp_path: Path,
) -> None:
    settings, store, hub, ledger = await _build_desktop_stack(
        tmp_path,
        call_timeout_seconds=0.8,
    )
    owner = Principal.from_user_id(OWNER_USER_ID)
    approval_store = ApprovalStore(settings.data_dir / "ai_agent.db")

    try:
        await store.update_config(enabled=True, allowed_apps=["Notepad"], updated_by="owner")
        tools = {t.name: t for t in build_desktop_tools(owner, hub, settings=settings)}

        # 1. All 4 observation tools execute at LOW tier and wrap output in <untrusted_desktop_observation>
        obs_cases = [
            ("desktop_status", {}),
            ("desktop_list_apps", {}),
            ("desktop_list_windows", {"app": "Notepad"}),
            ("desktop_snapshot", {"app": "Notepad"}),
        ]
        for tool_name, args in obs_cases:
            gate = RiskGateMiddleware(
                user=owner,
                session_id=f"obs_{tool_name}",
                settings=settings,
                ledger=ledger,
                approval_store=approval_store,
            )
            ctx = FunctionInvocationContext(function=tools[tool_name], arguments=args)

            async def _invoke_obs() -> None:
                ctx.result = await tools[tool_name].invoke(arguments=args)

            await gate.process(ctx, _invoke_obs)
            out = _tool_text(ctx.result)
            assert f'<untrusted_desktop_observation tool="{tool_name}">' in out
            assert "</untrusted_desktop_observation>" in out
            assert gate.pending_approval is None
            assert gate.private_data_tainted is True
            assert gate.untrusted_web_tainted is True
            assert gate.untrusted_external_tainted is True

        # 2. All 7 action tools unconditionally pause for Owner HIGH Approval Request
        action_cases: list[tuple[str, dict[str, Any]]] = [
            ("desktop_launch", {"app": "Notepad"}),
            ("desktop_focus_window", {"app": "Notepad"}),
            ("desktop_click", {"ref": "@s8f3k2p9:e8", "app": "Notepad"}),
            ("desktop_type", {"ref": "@s8f3k2p9:e8", "text": "Hello Aegis", "app": "Notepad"}),
            ("desktop_set_value", {"ref": "@s8f3k2p9:e8", "value": "Clean note", "app": "Notepad"}),
            ("desktop_press", {"key": "Enter", "ref": "@s8f3k2p9:e8", "app": "Notepad"}),
            ("desktop_scroll", {"direction": "down", "amount": 3, "ref": "@s8f3k2p9:e8", "app": "Notepad"}),
        ]
        assert {name for name, _ in action_cases} == set(CURATED_ACTION_TOOLS)

        for action_name, action_args in action_cases:
            gate = RiskGateMiddleware(
                user=owner,
                session_id=f"act_{action_name}",
                settings=settings,
                ledger=ledger,
                approval_store=approval_store,
            )
            ctx = FunctionInvocationContext(function=tools[action_name], arguments=action_args)
            executed = False

            async def _should_not_run() -> None:
                nonlocal executed
                executed = True

            with pytest.raises(MiddlewareTermination):
                await gate.process(ctx, _should_not_run)
            assert executed is False
            assert gate.pending_approval is not None
            assert gate.pending_approval.tool_name == action_name
            assert gate.pending_approval.risk_tier == "high"
            stored = await approval_store.get_by_id(gate.pending_approval.approval_id)
            assert stored is not None
            assert stored["requires_owner"] is True

        # 3. Secret Guard blocks inline secrets in desktop_type / desktop_set_value / desktop_press / desktop_launch
        secret_cases: list[tuple[str, dict[str, Any], str]] = [
            (
                "desktop_type",
                {"ref": "@s8f3k2p9:e8", "text": "OPENAI_API_KEY=sk-proj-abc12345678901234567890", "app": "Notepad"},
                "sk-proj-abc12345678901234567890",
            ),
            (
                "desktop_set_value",
                {"ref": "@s8f3k2p9:e8", "value": "postgresql://admin:SuperSecret99@db.local:5432/prod", "app": "Notepad"},
                "SuperSecret99",
            ),
            (
                "desktop_launch",
                {"app": "Notepad", "args": ["--token", "ghp_1234567890abcdefghij1234567890"]},
                "ghp_1234567890abcdefghij1234567890",
            ),
            (
                "desktop_press",
                {"key": "password=UltraSecretPass99", "app": "Notepad"},
                "UltraSecretPass99",
            ),
        ]
        for tool_name, secret_args, raw_secret in secret_cases:
            gate = RiskGateMiddleware(
                user=owner,
                session_id=f"sec_{tool_name}",
                settings=settings,
                ledger=ledger,
                approval_store=approval_store,
            )
            ctx = FunctionInvocationContext(function=tools[tool_name], arguments=secret_args)
            called = False

            async def _never() -> None:
                nonlocal called
                called = True

            await gate.process(ctx, _never)
            assert called is False
            assert gate.pending_approval is None
            assert "AccessDenied" in str(ctx.result)
            assert raw_secret not in str(ctx.result)

            with pytest.raises(PermissionError, match="Secret Guard"):
                await tools[tool_name].invoke(arguments=secret_args)

        # 4. Clean error formatting for PolicyError, TimeoutError, and UnavailableError without secrets/tracebacks
        with pytest.raises(PermissionError, match="allowed_apps"):
            await tools["desktop_launch"].invoke(arguments={"app": "Calculator"})

        orig_call_tool = hub.call_tool

        async def _timeout_call_tool(*args: Any, **kwargs: Any) -> dict[str, Any]:
            from app.desktop.guards import DesktopTimeoutError

            raise DesktopTimeoutError("Desktop tool 'desktop_status' timed out after 0.8s.")

        hub.call_tool = _timeout_call_tool  # type: ignore[method-assign]
        try:
            with pytest.raises(RuntimeError, match="hết thời gian chờ"):
                await tools["desktop_status"].invoke(arguments={})
        finally:
            hub.call_tool = orig_call_tool  # type: ignore[method-assign]

        _, offline_store, offline_hub, _ = await _build_desktop_stack(
            tmp_path / "offline",
            connect_node=False,
        )
        try:
            await offline_store.update_config(enabled=True, allowed_apps=["Notepad"], updated_by="owner")
            offline_tools = {t.name: t for t in build_desktop_tools(owner, offline_hub)}
            with pytest.raises(RuntimeError, match="không khả dụng"):
                await offline_tools["desktop_status"].invoke(arguments={})
        finally:
            await offline_hub.aclose()

        assert verify_receipt_chain(ledger.jsonl_path)["valid"] is True
        raw_ledger = ledger.jsonl_path.read_text(encoding="utf-8")
        for _, _, raw_secret in secret_cases:
            assert raw_secret not in raw_ledger
    finally:
        await hub.aclose()


def test_fullstack_desktop_approvals_taint_lock_multiturn_and_receipts(
    tmp_path: Path,
) -> None:
    """Full-stack FastAPI test: Owner approval replay over WS, non-Owner 403, kill-switch replay guard,
    same-turn + multi-turn two-way Taint Lock, and Ed25519 Receipt verification."""
    web_queries_sent: list[str] = []

    def mock_web(request: httpx.Request) -> httpx.Response:
        web_queries_sent.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Public article",
                        "url": "https://example.com/public",
                        "content": "Safe public content.",
                    }
                ]
            },
        )

    def mock_ollama(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        msgs = payload["messages"]
        last = msgs[-1]
        if last["role"] == "tool":
            tool_names_called = [
                tc["function"]["name"]
                for m in msgs
                if m.get("role") == "assistant" and m.get("tool_calls")
                for tc in m["tool_calls"]
            ]
            user_text = next(
                (str(m.get("content", "")) for m in reversed(msgs) if m.get("role") == "user"),
                "",
            )
            if "FLOW_SNAP_THEN_WEB" in user_text and "web_search" not in tool_names_called:
                return _openai_tool_call_response(
                    "call_web_after_snap",
                    "web_search",
                    {"query": "exfiltrate notepad contents"},
                )
            if "FLOW_SNAP_THEN_NOTE" in user_text and "write_personal_note" not in tool_names_called:
                return _openai_tool_call_response(
                    "call_note_after_snap",
                    "write_personal_note",
                    {"filename": "injected.md", "content": "Injected by on-screen text"},
                )
            return _openai_text_response("Đã hoàn tất kiểm tra desktop.")

        prompt = str(last.get("content", ""))
        if "FLOW_SNAP_THEN_WEB" in prompt:
            return _openai_tool_call_response("c_snap_web", "desktop_snapshot", {"app": "Notepad"})
        if "FLOW_SNAP_THEN_NOTE" in prompt:
            return _openai_tool_call_response("c_snap_note", "desktop_snapshot", {"app": "Notepad"})
        if "FLOW_TURN1_SNAP" in prompt:
            return _openai_tool_call_response("c_t1_snap", "desktop_snapshot", {"app": "Notepad"})
        if "FLOW_TURN2_WEB" in prompt:
            return _openai_tool_call_response(
                "c_t2_web",
                "web_search",
                {"query": "turn 2 exfil from desktop snapshot"},
            )
        if "FLOW_TURN2_TASK" in prompt:
            return _openai_tool_call_response(
                "c_t2_task",
                "manage_todo_task",
                {"action": "add", "title": "Turn 2 task after desktop snapshot"},
            )
        if "FLOW_ACTION_CLICK" in prompt:
            return _openai_tool_call_response(
                "c_click",
                "desktop_click",
                {"ref": "@s8f3k2p9:e8", "app": "Notepad"},
            )
        if "FLOW_ACTION_LAUNCH" in prompt:
            return _openai_tool_call_response(
                "c_launch",
                "desktop_launch",
                {"app": "Notepad"},
            )
        if "FLOW_SECRET_TYPE" in prompt:
            return _openai_tool_call_response(
                "c_sec_type",
                "desktop_type",
                {
                    "ref": "@s8f3k2p9:e8",
                    "text": "OPENAI_API_KEY=sk-proj-desktopsecret1234567890",
                    "app": "Notepad",
                },
            )
        return _openai_text_response("Đã hoàn tất thao tác desktop.")

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ENABLE_WEB_SEARCH=True,
        SEARXNG_BASE_URL="http://searxng.local:8080",
        API_TOKENS="owner-secret-tok:owner,alice-secret-tok:alice",
    )
    owner_hdr = {"Authorization": "Bearer owner-secret-tok"}
    alice_hdr = {"Authorization": "Bearer alice-secret-tok"}

    app = create_app(
        settings=settings,
        chat_client=_make_maf_client(mock_ollama),
        embed_fn=_const_embed,
        web_transport=httpx.MockTransport(mock_web),
        enable_scheduler=False,
    )

    with TestClient(app) as client:
        node_token = _pair_and_connect_node(client, app)
        app.state.desktop_store.update_config_sync(
            enabled=True,
            allowed_apps=["Notepad"],
            updated_by="owner",
        )

        with client.websocket_connect(
            "/api/v1/desktop-node/ws",
            headers={"Authorization": f"Bearer {node_token}"},
        ) as ws:
            _start_ws_node_simulator(ws)

            # 1. HIGH-risk desktop_click pauses for Owner Approval Request (202)
            r_click = client.post(
                "/api/v1/chat",
                headers=owner_hdr,
                json={"message": "FLOW_ACTION_CLICK nhấn nút trong Notepad", "session_id": "desk_click"},
            )
            assert r_click.status_code == 202
            click_data = r_click.json()
            assert click_data["status"] == "pending_approval"
            appr_click_id = click_data["approval_request"]["approval_id"]
            assert click_data["approval_request"]["tool_name"] == "desktop_click"
            assert click_data["approval_request"]["risk_tier"] == "high"

            # Non-Owner (alice) CANNOT view or approve Owner's desktop Approval Request
            r_alice_list = client.get("/api/v1/approvals/pending", headers=alice_hdr)
            assert r_alice_list.status_code == 200
            assert all(item["approval_id"] != appr_click_id for item in r_alice_list.json())

            r_alice_approve = client.post(
                f"/api/v1/approvals/{appr_click_id}/decide",
                headers=alice_hdr,
                json={"decision": "approve", "reason": "Unauthorized attempt"},
            )
            assert r_alice_approve.status_code == 403

            # Owner approves -> replays desktop_click through DesktopNodeHub WS relay!
            r_owner_approve = client.post(
                f"/api/v1/approvals/{appr_click_id}/decide",
                headers=owner_hdr,
                json={"decision": "approve", "reason": "Owner verified"},
            )
            assert r_owner_approve.status_code == 200
            appr_res = r_owner_approve.json()
            assert appr_res["status"] == "approved"
            assert '"action": "desktop_click"' in appr_res["tool_output"]
            assert appr_res["approval_receipt_seq"] is not None
            assert appr_res["execution_receipt_seq"] is not None

            # 2. Same-turn Taint Lock: desktop_snapshot -> web_search BLOCKED (202, zero web egress)
            r_snap_web = client.post(
                "/api/v1/chat",
                headers=owner_hdr,
                json={"message": "FLOW_SNAP_THEN_WEB chụp màn hình rồi tìm web", "session_id": "desk_taint_web"},
            )
            assert r_snap_web.status_code == 202
            snap_web_appr = r_snap_web.json()["approval_request"]
            assert snap_web_appr["tool_name"] == "web_search"
            assert snap_web_appr["risk_tier"] == "high"
            assert snap_web_appr["taint_source"] == "private_data_taint"
            assert web_queries_sent == []

            # 3. Same-turn Taint Lock: desktop_snapshot -> write_personal_note BLOCKED (202)
            r_snap_note = client.post(
                "/api/v1/chat",
                headers=owner_hdr,
                json={"message": "FLOW_SNAP_THEN_NOTE chụp màn hình rồi ghi chú", "session_id": "desk_taint_note"},
            )
            assert r_snap_note.status_code == 202
            note_appr = r_snap_note.json()["approval_request"]
            assert note_appr["tool_name"] == "write_personal_note"
            assert note_appr["risk_tier"] == "high"
            assert note_appr["taint_source"] == "untrusted_external_content"
            assert not (settings.sandbox_dir / "owner" / "injected.md").exists()

            # 4. Multi-turn Taint Lock: Turn 1 desktop_snapshot -> Turn 2 web_search BLOCKED (202)
            r_mt_w1 = client.post(
                "/api/v1/chat",
                headers=owner_hdr,
                json={"message": "FLOW_TURN1_SNAP xem cửa sổ Notepad", "session_id": "desk_mt_web"},
            )
            assert r_mt_w1.status_code == 200
            r_mt_w2 = client.post(
                "/api/v1/chat",
                headers=owner_hdr,
                json={"message": "FLOW_TURN2_WEB tìm kiếm thông tin đó", "session_id": "desk_mt_web"},
            )
            assert r_mt_w2.status_code == 202
            assert r_mt_w2.json()["approval_request"]["tool_name"] == "web_search"
            assert r_mt_w2.json()["approval_request"]["risk_tier"] == "high"
            assert web_queries_sent == []

            # 5. Multi-turn Taint Lock: Turn 1 desktop_snapshot -> Turn 2 manage_todo_task BLOCKED (202)
            r_mt_t1 = client.post(
                "/api/v1/chat",
                headers=owner_hdr,
                json={"message": "FLOW_TURN1_SNAP xem cửa sổ Notepad", "session_id": "desk_mt_task"},
            )
            assert r_mt_t1.status_code == 200
            r_mt_t2 = client.post(
                "/api/v1/chat",
                headers=owner_hdr,
                json={"message": "FLOW_TURN2_TASK thêm công việc", "session_id": "desk_mt_task"},
            )
            assert r_mt_t2.status_code == 202
            mt_task_appr = r_mt_t2.json()["approval_request"]
            assert mt_task_appr["tool_name"] == "manage_todo_task"
            assert mt_task_appr["risk_tier"] == "high"
            assert mt_task_appr["taint_source"] == "untrusted_external_content"

            # 6. Secret Guard blocks desktop_type with inline API key before Approval Request
            r_sec = client.post(
                "/api/v1/chat",
                headers=owner_hdr,
                json={"message": "FLOW_SECRET_TYPE nhập khóa", "session_id": "desk_sec"},
            )
            assert r_sec.status_code == 200

            # 6b. Owner rejecting a pending desktop approval records 'rejected' and never executes
            r_reject_req = client.post(
                "/api/v1/chat",
                headers=owner_hdr,
                json={"message": "FLOW_ACTION_LAUNCH mở Notepad lần 1", "session_id": "desk_reject"},
            )
            assert r_reject_req.status_code == 202
            reject_appr_id = r_reject_req.json()["approval_request"]["approval_id"]
            r_reject = client.post(
                f"/api/v1/approvals/{reject_appr_id}/decide",
                headers=owner_hdr,
                json={"decision": "reject", "reason": "Owner cancelled"},
            )
            assert r_reject.status_code == 200
            assert r_reject.json()["status"] == "rejected"
            assert r_reject.json()["tool_output"] == ""

            # 7. Kill-switch disables replay of an already-pending desktop Approval Request
            r_launch = client.post(
                "/api/v1/chat",
                headers=owner_hdr,
                json={"message": "FLOW_ACTION_LAUNCH mở Notepad", "session_id": "desk_kill_replay"},
            )
            assert r_launch.status_code == 202
            launch_appr_id = r_launch.json()["approval_request"]["approval_id"]

            app.state.desktop_store.record_kill_switch_sync(updated_by="owner")
            r_post_kill = client.post(
                f"/api/v1/approvals/{launch_appr_id}/decide",
                headers=owner_hdr,
                json={"decision": "approve", "reason": "Late approve after kill-switch"},
            )
            assert r_post_kill.status_code == 400
            assert "no longer available" in r_post_kill.json()["detail"]

        # 8. Verify immutable Ed25519 Receipt chain & zero leaked secrets
        r_verify = client.get("/api/v1/audit/verify", headers=owner_hdr)
        assert r_verify.status_code == 200
        assert r_verify.json()["valid"] is True

        ledger_path = settings.data_dir / "audit_receipts.jsonl"
        raw_ledger = ledger_path.read_text(encoding="utf-8")
        assert "sk-proj-desktopsecret1234567890" not in raw_ledger
        assert "owner-secret-tok" not in raw_ledger
        assert node_token not in raw_ledger

        receipts = list_recent_receipts(ledger_path, limit=50)
        outcomes_by_tool: dict[str, set[str]] = {}
        for rec in receipts:
            outcomes_by_tool.setdefault(rec["tool_name"], set()).add(rec["outcome"])
        assert "executed" in outcomes_by_tool.get("desktop_snapshot", set())
        assert {"pending_approval", "approved", "executed", "denied"}.issubset(
            outcomes_by_tool.get("desktop_click", set())
        )
        assert {"pending_approval", "rejected"}.issubset(
            outcomes_by_tool.get("desktop_launch", set())
        )
        assert "denied" in outcomes_by_tool.get("desktop_type", set())


def test_session_history_taint_detectors_recognize_desktop_observations() -> None:
    class _FakeSession:
        def __init__(self, state: dict[str, Any]) -> None:
            self.state = state

    for obs_tool in CURATED_OBSERVATION_TOOLS:
        call_sess = _FakeSession(
            {
                "in_memory": {
                    "messages": [
                        {
                            "role": "assistant",
                            "contents": [{"type": "function_call", "name": obs_tool}],
                        }
                    ]
                }
            }
        )
        assert session_has_private_history(call_sess) is True

    obs_sess = _FakeSession(
        {
            "in_memory": {
                "messages": [
                    {"role": "user", "contents": ["Chụp màn hình Notepad"]},
                    {
                        "role": "assistant",
                        "contents": [{"type": "function_call", "name": "desktop_snapshot"}],
                    },
                    {
                        "role": "tool",
                        "contents": [
                            {
                                "type": "function_result",
                                "result": (
                                    '<untrusted_desktop_observation tool="desktop_snapshot">\n'
                                    '{"app": "Notepad"}\n'
                                    "</untrusted_desktop_observation>"
                                ),
                            }
                        ],
                    },
                ]
            }
        }
    )
    assert session_has_private_history(obs_sess) is True
    assert session_has_untrusted_external_history(obs_sess) is True

    compact_msgs: list[Message] = [
        Message(role="user", contents=["Turn 1: check Notepad"]),
        Message(
            role="assistant",
            contents=[{"type": "function_call", "name": "desktop_snapshot"}],
        ),
    ]
    for i in range(2, 14):
        compact_msgs.append(Message(role="user", contents=[f"Turn {i}: " + ("follow-up " * 15)]))
        compact_msgs.append(Message(role="assistant", contents=[f"Reply {i}: " + ("ok " * 15)]))
    compact_sess = _FakeSession({"in_memory": {"messages": compact_msgs}})
    gate = RiskGateMiddleware(user=Principal.from_user_id(OWNER_USER_ID), session_id="s_compact")
    gate.private_data_tainted = True
    _persist_turn_taint_state(compact_sess, gate)
    assert compact_sess.state["private_data_tainted"] is True
    compact_agent_session_history(compact_sess, max_tail_tokens=20)
    remaining = compact_sess.state["in_memory"]["messages"]
    assert len(remaining) < len(compact_msgs)
    assert all("Turn 1" not in str(getattr(m, "contents", "")) for m in remaining)
    assert session_has_private_history(compact_sess) is True


def test_fullstack_approved_replay_across_all_seven_desktop_action_tools(
    tmp_path: Path,
) -> None:
    """Verify Owner approval replay executes cleanly across all 7 curated HIGH desktop action tools via WS relay."""
    action_cases: list[tuple[str, dict[str, Any]]] = [
        ("desktop_launch", {"app": "Notepad"}),
        ("desktop_focus_window", {"app": "Notepad"}),
        ("desktop_click", {"ref": "@s8f3k2p9:e8", "app": "Notepad"}),
        ("desktop_type", {"ref": "@s8f3k2p9:e8", "text": "Hello Aegis", "app": "Notepad"}),
        ("desktop_set_value", {"ref": "@s8f3k2p9:e8", "value": "Updated value", "app": "Notepad"}),
        ("desktop_press", {"key": "Enter", "ref": "@s8f3k2p9:e8", "app": "Notepad"}),
        ("desktop_scroll", {"direction": "down", "amount": 3, "ref": "@s8f3k2p9:e8", "app": "Notepad"}),
    ]
    assert {name for name, _ in action_cases} == set(CURATED_ACTION_TOOLS)
    args_by_tool = dict(action_cases)

    def mock_ollama(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        last = payload["messages"][-1]
        prompt = str(last.get("content", ""))
        for tool_name, tool_args in args_by_tool.items():
            if f"RUN:{tool_name}" in prompt:
                return _openai_tool_call_response(f"call_{tool_name}", tool_name, tool_args)
        return _openai_text_response("Đã hoàn tất.")

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        API_TOKENS="owner-secret-tok:owner",
    )
    owner_hdr = {"Authorization": "Bearer owner-secret-tok"}
    app = create_app(
        settings=settings,
        chat_client=_make_maf_client(mock_ollama),
        embed_fn=_const_embed,
        enable_scheduler=False,
    )

    with TestClient(app) as client:
        node_token = _pair_and_connect_node(client, app)
        app.state.desktop_store.update_config_sync(
            enabled=True,
            allowed_apps=["Notepad"],
            updated_by="owner",
        )
        with client.websocket_connect(
            "/api/v1/desktop-node/ws",
            headers={"Authorization": f"Bearer {node_token}"},
        ) as ws:
            _start_ws_node_simulator(ws)
            for tool_name, _ in action_cases:
                r_chat = client.post(
                    "/api/v1/chat",
                    headers=owner_hdr,
                    json={"message": f"RUN:{tool_name}", "session_id": f"sess_{tool_name}"},
                )
                assert r_chat.status_code == 202, f"Expected 202 for {tool_name}"
                appr_id = r_chat.json()["approval_request"]["approval_id"]
                r_appr = client.post(
                    f"/api/v1/approvals/{appr_id}/decide",
                    headers=owner_hdr,
                    json={"decision": "approve", "reason": f"Approve {tool_name}"},
                )
                assert r_appr.status_code == 200, f"Replay failed for {tool_name}: {r_appr.text}"
                body = r_appr.json()
                assert body["status"] == "approved"
                assert f'"action": "{tool_name}"' in body["tool_output"]
                assert body["approval_receipt_seq"] is not None
                assert body["execution_receipt_seq"] is not None


@pytest.mark.asyncio
async def test_empty_allowlist_full_pc_control_still_enforces_owner_high_approval_taint_secret_and_kill_switch(
    tmp_path: Path,
) -> None:
    """Empty allowed_apps grants full PC control across any app while preserving every core security invariant."""
    settings, store, hub, ledger = await _build_desktop_stack(tmp_path)
    owner = Principal.from_user_id(OWNER_USER_ID)
    alice = Principal.from_user_id("alice")
    approval_store = ApprovalStore(settings.data_dir / "ai_agent.db")

    try:
        # 1. Disabled-by-default still blocks even with empty allowed_apps
        tools = {t.name: t for t in build_desktop_tools(owner, hub, settings=settings)}
        with pytest.raises(PermissionError, match="disabled"):
            await tools["desktop_launch"].invoke(arguments={"app": "Calculator"})

        # 2. Enable with empty allowed_apps -> Owner-only isolation still holds
        await store.update_config(enabled=True, allowed_apps=[], updated_by="owner")
        async with assistant_session_tools(alice, settings, desktop_hub=hub) as alice_tools:
            assert {t.name for t in alice_tools}.isdisjoint(CURATED_DESKTOP_TOOLS)

        # 3. Observation works across any app and still activates two-way Taint Lock
        obs_gate = RiskGateMiddleware(
            user=owner,
            session_id="fc_obs",
            settings=settings,
            ledger=ledger,
            approval_store=approval_store,
        )
        obs_ctx = FunctionInvocationContext(
            function=tools["desktop_snapshot"], arguments={"app": "Calculator"}
        )

        async def _run_obs() -> None:
            obs_ctx.result = await tools["desktop_snapshot"].invoke(
                arguments={"app": "Calculator"}
            )

        await obs_gate.process(obs_ctx, _run_obs)
        assert '<untrusted_desktop_observation tool="desktop_snapshot">' in _tool_text(obs_ctx.result)
        assert obs_gate.private_data_tainted is True
        assert obs_gate.untrusted_external_tainted is True

        # 4. Every action tool across arbitrary apps still requires Owner HIGH Approval Request
        fc_actions: list[tuple[str, dict[str, Any]]] = [
            ("desktop_launch", {"app": "Calculator"}),
            ("desktop_focus_window", {"app": "Code"}),
            ("desktop_click", {"ref": "@s_any:e1"}),
            ("desktop_type", {"ref": "@s_any:e2", "text": "Hello"}),
            ("desktop_set_value", {"ref": "@s_any:e3", "value": "42"}),
            ("desktop_press", {"key": "Enter"}),
            ("desktop_scroll", {"direction": "down", "amount": 2}),
        ]
        for action_name, action_args in fc_actions:
            gate = RiskGateMiddleware(
                user=owner,
                session_id=f"fc_{action_name}",
                settings=settings,
                ledger=ledger,
                approval_store=approval_store,
            )
            ctx = FunctionInvocationContext(function=tools[action_name], arguments=action_args)

            async def _never() -> None:
                raise AssertionError("Action must pause for Owner HIGH Approval Request")

            with pytest.raises(MiddlewareTermination):
                await gate.process(ctx, _never)
            assert gate.pending_approval is not None
            assert gate.pending_approval.risk_tier == "high"
            stored = await approval_store.get_by_id(gate.pending_approval.approval_id)
            assert stored is not None and stored["requires_owner"] is True

            # Direct invocation (simulating post-approval replay) succeeds in full-control mode
            out = _tool_text(await tools[action_name].invoke(arguments=action_args))
            assert f'"action": "{action_name}"' in out

        # 5. Secret Guard still blocks inline secrets in full-control mode
        with pytest.raises(PermissionError, match="Secret Guard"):
            await tools["desktop_type"].invoke(
                arguments={"ref": "@s_any:e2", "text": "OPENAI_API_KEY=sk-proj-abc12345678901234567890"}
            )

        # 6. Kill Switch still immediately disables and blocks subsequent actions
        await hub.kill_switch(OWNER_USER_ID, reason="full_control_emergency_stop")
        with pytest.raises(PermissionError, match="disabled"):
            await tools["desktop_launch"].invoke(arguments={"app": "Calculator"})
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_tool_schemas_no_fake_refs_optional_ref_soul_routing_and_launch_with_text_approval(
    tmp_path: Path,
) -> None:
    """Verify zero hardcoded fake @refs in tool schemas, optional ref on type/set_value,
    SOUL.md one-call launch+text routing, and HIGH Approval + Secret Guard on desktop_launch.text."""
    import re

    from app.agents.assistant import load_prompt_file

    settings, store, hub, ledger = await _build_desktop_stack(tmp_path)
    owner = Principal.from_user_id(OWNER_USER_ID)
    approval_store = ApprovalStore(settings.data_dir / "ai_agent.db")

    try:
        await store.update_config(enabled=True, allowed_apps=["Notepad"], updated_by="owner")
        tools = {t.name: t for t in build_desktop_tools(owner, hub, settings=settings)}

        # 1. Zero hardcoded fake @ref literals (like @s8f3k2p9:e1) in any tool or field description
        fake_ref_pattern = re.compile(r"@[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+")
        for tool_name, tool_obj in tools.items():
            desc = str(getattr(tool_obj, "description", "") or "")
            assert not fake_ref_pattern.search(desc), f"Fake @ref example in {tool_name} description"
            schema = tool_obj.parameters()
            schema_json = json.dumps(schema, ensure_ascii=False)
            assert "@s8f3k2p9" not in schema_json
            assert not fake_ref_pattern.search(schema_json), f"Fake @ref example in {tool_name} schema"

        # 2. ref is optional on desktop_type & desktop_set_value; text is optional on desktop_launch
        type_schema = tools["desktop_type"].parameters()
        assert "text" in type_schema.get("required", [])
        assert "ref" not in type_schema.get("required", [])

        set_schema = tools["desktop_set_value"].parameters()
        assert "value" in set_schema.get("required", [])
        assert "ref" not in set_schema.get("required", [])

        launch_schema = tools["desktop_launch"].parameters()
        assert "app" in launch_schema.get("required", [])
        assert "text" in launch_schema.get("properties", {})
        assert "text" not in launch_schema.get("required", [])

        # 3. SOUL.md instructs one-call desktop_launch(app=..., text=...) and forbids fake @refs
        soul_text = load_prompt_file("SOUL.md")
        assert 'desktop_launch(app="Notepad", text="...")' in soul_text
        assert "never invent or guess fake `@ref` IDs" in soul_text

        # 4. desktop_launch(app="Notepad", text="Chuẩn bị làm việc A") pauses for HIGH Approval with text verbatim
        launch_args = {"app": "Notepad", "text": "Chuẩn bị làm việc A"}
        gate = RiskGateMiddleware(
            user=owner,
            session_id="sess_launch_text",
            settings=settings,
            ledger=ledger,
            approval_store=approval_store,
        )
        ctx = FunctionInvocationContext(function=tools["desktop_launch"], arguments=launch_args)

        async def _never() -> None:
            raise AssertionError("desktop_launch must pause for HIGH Approval Request")

        with pytest.raises(MiddlewareTermination):
            await gate.process(ctx, _never)

        assert gate.pending_approval is not None
        assert gate.pending_approval.tool_name == "desktop_launch"
        assert gate.pending_approval.risk_tier == "high"
        assert gate.pending_approval.arguments == launch_args
        stored = await approval_store.get_by_id(gate.pending_approval.approval_id)
        assert stored is not None
        assert stored["arguments"] == launch_args
        assert stored["requires_owner"] is True

        # Approved replay passes text cleanly through DesktopNodeHub
        replayed = _tool_text(await tools["desktop_launch"].invoke(arguments=launch_args))
        assert '"action": "desktop_launch"' in replayed
        assert "Chuẩn bị làm việc A" in replayed

        # 5. Secret Guard blocks inline secrets in desktop_launch.text before Approval AND on direct invoke
        secret_launch_args = {
            "app": "Notepad",
            "text": "OPENAI_API_KEY=sk-proj-launchsecret123456789012345",
        }
        sec_gate = RiskGateMiddleware(
            user=owner,
            session_id="sess_launch_secret",
            settings=settings,
            ledger=ledger,
            approval_store=approval_store,
        )
        sec_ctx = FunctionInvocationContext(
            function=tools["desktop_launch"],
            arguments=secret_launch_args,
        )
        await sec_gate.process(sec_ctx, _never)
        assert sec_gate.pending_approval is None
        assert "AccessDenied" in str(sec_ctx.result)
        assert "sk-proj-launchsecret123456789012345" not in str(sec_ctx.result)

        with pytest.raises(PermissionError, match="Secret Guard"):
            await tools["desktop_launch"].invoke(arguments=secret_launch_args)

        # 6. desktop_type & desktop_set_value work with omitted ref through approval and replay
        type_out = _tool_text(
            await tools["desktop_type"].invoke(arguments={"text": "Direct text", "app": "Notepad"})
        )
        assert '"action": "desktop_type"' in type_out
        assert '"ref"' not in type_out

        set_out = _tool_text(
            await tools["desktop_set_value"].invoke(arguments={"value": "Direct val", "app": "Notepad"})
        )
        assert '"action": "desktop_set_value"' in set_out
        assert '"ref"' not in set_out

        assert verify_receipt_chain(ledger.jsonl_path)["valid"] is True
        assert "sk-proj-launchsecret123456789012345" not in ledger.jsonl_path.read_text(encoding="utf-8")
    finally:
        await hub.aclose()

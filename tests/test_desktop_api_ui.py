from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import chromadb
import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app
from app.security.access_policy import OWNER_USER_ID


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.1, 0.2, 0.3] for _ in texts]


def _build_stub_chat_client() -> OpenAIChatCompletionClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(
            200,
            json={
                "id": "c-desktop-api",
                "object": "chat.completion",
                "created": 1700001000,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "OK"},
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


def _create_desktop_test_app(tmp_path: Path) -> Any:
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    uploads_dir = data_dir / "knowledge_uploads"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
        ALLOWED_INGEST_DIRS=str(uploads_dir),
        backend_port=8001,
        agent_desktop_call_timeout_seconds=5.0,
    )
    return create_app(
        settings=settings,
        chat_client=_build_stub_chat_client(),
        chroma_client=chromadb.EphemeralClient(),
        embed_fn=_const_embed,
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


def _pair_node(client: TestClient, app: Any, name: str = "Owner PC") -> tuple[str, str]:
    code, _, _ = app.state.desktop_node_store.create_pairing_code_sync(
        OWNER_USER_ID, node_name=name
    )
    res = client.post(
        "/api/v1/desktop-node/pair",
        json={"code": code, "hostname": "owner-pc", "platform": "windows"},
    )
    assert res.status_code == 200
    body = res.json()
    return str(body["node_id"]), str(body["node_token"])


def _start_probe_node_simulator(
    ws: Any,
    *,
    probe_response: dict[str, Any] | None = None,
) -> tuple[threading.Thread, list[dict[str, Any]]]:
    kills: list[dict[str, Any]] = []
    default_probe = {
        "ok": True,
        "binary_available": True,
        "binary_configured": "agent-desktop",
        "binary_resolved": "C:\\tools\\agent-desktop.exe",
        "driver_healthy": True,
        "status": {"healthy": True, "driver": "uia"},
        "error": None,
        "hostname": "owner-pc",
        "platform": "windows",
        "process_running": True,
        "process_pid": 4242,
    }

    def _loop() -> None:
        while True:
            try:
                frame = ws.receive_json()
            except Exception:  # noqa: BLE001
                break
            if not isinstance(frame, dict):
                continue
            if frame.get("type") == "probe_status":
                ws.send_json(
                    {
                        "type": "probe_result",
                        "request_id": frame.get("request_id"),
                        **(probe_response or default_probe),
                    }
                )
            elif frame.get("type") == "kill_switch":
                kills.append(frame)
                break

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    return thread, kills


def test_desktop_endpoints_enforce_direct_owner_only_auth_and_default_status(tmp_path: Path) -> None:
    app = _create_desktop_test_app(tmp_path)

    with TestClient(app) as client:
        owner_headers, alice_headers = _bootstrap_owner_and_alice(client)
        impersonated_headers = {**owner_headers, "X-Act-As-User": "alice"}

        endpoints = [
            ("GET", "/api/v1/owner/desktop/status", None),
            ("PUT", "/api/v1/owner/desktop/config", {"enabled": True, "allowed_apps": ["Notepad"]}),
            ("POST", "/api/v1/owner/desktop/test", None),
            ("POST", "/api/v1/owner/desktop/kill-switch", {"reason": "test"}),
        ]

        for method, path, payload in endpoints:
            unauth = client.request(method, path, json=payload)
            assert unauth.status_code == 401, f"Expected 401 unauthenticated for {method} {path}"

            non_owner = client.request(method, path, headers=alice_headers, json=payload)
            assert non_owner.status_code == 403, f"Expected 403 non-Owner for {method} {path}"

            impersonated = client.request(method, path, headers=impersonated_headers, json=payload)
            assert impersonated.status_code == 403, f"Expected 403 impersonated for {method} {path}"

        status_res = client.get("/api/v1/owner/desktop/status", headers=owner_headers)
        assert status_res.status_code == 200
        body = status_res.json()
        assert body["enabled"] is False
        assert body["binary_available"] is False
        assert body["binary_error"]
        assert body["process_running"] is False
        assert body["process_pid"] is None
        assert body["allowed_apps"] == []
        assert body["online_node_count"] == 0
        assert body["paired_node_count"] == 0
        assert len(body["curated_observation_tools"]) == 4
        assert len(body["curated_action_tools"]) == 7
        assert body["observation_risk_tier"] == "low"
        assert body["action_risk_tier"] == "high"
        assert body["owner_only"] is True
        assert body["taint_lock"] is True


def test_desktop_config_validation_persistence_and_receipt(
    tmp_path: Path,
) -> None:
    app = _create_desktop_test_app(tmp_path)

    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)
        node_id, node_tok = _pair_node(client, app)

        bad_apps = client.put(
            "/api/v1/owner/desktop/config",
            headers=owner_headers,
            json={"allowed_apps": ["Notepad\x00"]},
        )
        assert bad_apps.status_code == 400

        for bad_path in (
            "agent-desktop\nrm -rf /",
            "agent-desktop;whoami",
            "agent-desktop | cat /etc/passwd",
            "agent-desktop & calc",
            "$(whoami)",
            "powershell.exe",
            "cmd.exe",
            r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            'agent-desktop"foo',
        ):
            bad_bin = client.put(
                "/api/v1/owner/desktop/config",
                headers=owner_headers,
                json={"binary_path": bad_path},
            )
            assert bad_bin.status_code == 400, f"Expected 400 for unsafe binary_path={bad_path!r}"

        ok_cfg = client.put(
            "/api/v1/owner/desktop/config",
            headers=owner_headers,
            json={
                "enabled": True,
                "allowed_apps": ["  Notepad ", "notepad", "Calculator", "Code"],
            },
        )
        assert ok_cfg.status_code == 200
        cfg_body = ok_cfg.json()
        assert cfg_body["enabled"] is True
        assert cfg_body["allowed_apps"] == ["Notepad", "Calculator", "Code"]
        assert cfg_body["updated_by"] == "owner"
        assert cfg_body["updated_at"]

        with client.websocket_connect(
            "/api/v1/desktop-node/ws",
            headers={"Authorization": f"Bearer {node_tok}"},
        ) as ws:
            _start_probe_node_simulator(ws)
            probe_res = client.post("/api/v1/owner/desktop/test", headers=owner_headers)
            assert probe_res.status_code == 200
            assert probe_res.json()["ok"] is True
            assert probe_res.json()["node_id"] == node_id

            running_st = client.get("/api/v1/owner/desktop/status", headers=owner_headers).json()
            assert running_st["online_node_count"] == 1
            assert running_st["process_running"] is True

            disable_res = client.put(
                "/api/v1/owner/desktop/config",
                headers=owner_headers,
                json={"enabled": False},
            )
            assert disable_res.status_code == 200
            dis_body = disable_res.json()
            assert dis_body["enabled"] is False
            assert dis_body["allowed_apps"] == ["Notepad", "Calculator", "Code"]

        rec_res = client.get("/api/v1/owner/receipts", headers=owner_headers)
        assert rec_res.status_code == 200
        rec_body = rec_res.json()
        assert rec_body["verification"]["valid"] is True
        config_receipts = [
            r
            for r in rec_body["receipts"]
            if r.get("type") == "owner.admin.v1"
            and r.get("tool_name") == "update_desktop_automation_config"
        ]
        assert len(config_receipts) >= 2


def test_desktop_connectivity_test_healthy_offline_and_unhealthy_driver(tmp_path: Path) -> None:
    # 1. Healthy online Desktop Node works even while enabled=False
    healthy_app = _create_desktop_test_app(tmp_path / "healthy")
    with TestClient(healthy_app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)
        node_id, node_tok = _pair_node(client, healthy_app)
        with client.websocket_connect(
            "/api/v1/desktop-node/ws",
            headers={"Authorization": f"Bearer {node_tok}"},
        ) as ws:
            _start_probe_node_simulator(ws)
            res = client.post("/api/v1/owner/desktop/test", headers=owner_headers)
            assert res.status_code == 200
            body = res.json()
            assert body["ok"] is True
            assert body["enabled"] is False
            assert body["online"] is True
            assert body["node_id"] == node_id
            assert body["binary_available"] is True
            assert body["driver_healthy"] is True
            assert isinstance(body["driver_status"], dict)
            assert body["driver_status"]["healthy"] is True
            assert body["error"] is None

    # 2. Offline (no connected Desktop Node) degrades cleanly with HTTP 200 and structured error
    offline_app = _create_desktop_test_app(tmp_path / "offline")
    with TestClient(offline_app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)
        res = client.post("/api/v1/owner/desktop/test", headers=owner_headers)
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is False
        assert body["online"] is False
        assert body["binary_available"] is False
        assert body["driver_healthy"] is False
        assert body["error"]
        assert body["detail"]

    # 3. Unhealthy OS driver payload returns driver_healthy=False and is reflected in GET /status
    unhealthy_app = _create_desktop_test_app(tmp_path / "unhealthy")
    with TestClient(unhealthy_app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)
        _, node_tok = _pair_node(client, unhealthy_app)
        with client.websocket_connect(
            "/api/v1/desktop-node/ws",
            headers={"Authorization": f"Bearer {node_tok}"},
        ) as ws:
            _start_probe_node_simulator(
                ws,
                probe_response={
                    "ok": False,
                    "binary_available": True,
                    "driver_healthy": False,
                    "status": {"healthy": False, "error": "Accessibility permission denied"},
                    "error": "Accessibility permission denied",
                },
            )
            res = client.post("/api/v1/owner/desktop/test", headers=owner_headers)
            assert res.status_code == 200
            body = res.json()
            assert body["ok"] is False
            assert body["binary_available"] is True
            assert body["driver_healthy"] is False
            assert body["error"] and "Accessibility permission denied" in body["error"]

            st = client.get("/api/v1/owner/desktop/status", headers=owner_headers).json()
            assert st["binary_available"] is True
            assert st["driver_healthy"] is False
            assert st["driver_error"] and "Accessibility permission denied" in st["driver_error"]
            assert st["last_probed_at"]


def test_kill_switch_and_disable_cancel_pending_desktop_approvals_only(tmp_path: Path) -> None:
    """Kill Switch and PUT /config (enabled=False) cancel pending desktop approvals so re-enabling cannot replay them."""
    app = _create_desktop_test_app(tmp_path)
    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)
        client.put(
            "/api/v1/owner/desktop/config",
            headers=owner_headers,
            json={"enabled": True, "allowed_apps": ["Notepad"]},
        )

        desk_appr_1 = asyncio.run(
            app.state.approval_store.create_pending(
                session_id="s_ks_1",
                user_id="owner",
                tool_name="desktop_launch",
                arguments={"app": "Notepad"},
                risk_tier="high",
                requires_owner=True,
            )
        )
        other_appr = asyncio.run(
            app.state.approval_store.create_pending(
                session_id="s_ks_other",
                user_id="owner",
                tool_name="delete_sandbox_file",
                arguments={"path": "notes.md"},
                risk_tier="high",
                requires_owner=False,
            )
        )

        ks_res = client.post(
            "/api/v1/owner/desktop/kill-switch",
            headers=owner_headers,
            json={"reason": "stale approval guard"},
        )
        assert ks_res.status_code == 200
        assert ks_res.json()["cancelled_approvals"] == 1

        stored_desk_1 = asyncio.run(app.state.approval_store.get_by_id(desk_appr_1.approval_id))
        stored_other = asyncio.run(app.state.approval_store.get_by_id(other_appr.approval_id))
        assert stored_desk_1 is not None and stored_desk_1["status"] == "cancelled"
        assert stored_other is not None and stored_other["status"] == "pending"

        client.put(
            "/api/v1/owner/desktop/config",
            headers=owner_headers,
            json={"enabled": True},
        )
        replay_1 = client.post(
            f"/api/v1/approvals/{desk_appr_1.approval_id}/decide",
            headers=owner_headers,
            json={"decision": "approve", "reason": "Try stale replay"},
        )
        assert replay_1.status_code == 409

        desk_appr_2 = asyncio.run(
            app.state.approval_store.create_pending(
                session_id="s_dis_2",
                user_id="owner",
                tool_name="desktop_click",
                arguments={"ref": "@s1:e1", "app": "Notepad"},
                risk_tier="high",
                requires_owner=True,
            )
        )
        dis_res = client.put(
            "/api/v1/owner/desktop/config",
            headers=owner_headers,
            json={"enabled": False},
        )
        assert dis_res.status_code == 200
        assert dis_res.json()["cancelled_approvals"] == 1

        stored_desk_2 = asyncio.run(app.state.approval_store.get_by_id(desk_appr_2.approval_id))
        assert stored_desk_2 is not None and stored_desk_2["status"] == "cancelled"
        client.put(
            "/api/v1/owner/desktop/config",
            headers=owner_headers,
            json={"enabled": True},
        )
        replay_2 = client.post(
            f"/api/v1/approvals/{desk_appr_2.approval_id}/decide",
            headers=owner_headers,
            json={"decision": "approve", "reason": "Try stale replay after disable"},
        )
        assert replay_2.status_code == 409


def test_desktop_kill_switch_disconnects_live_node_and_records_verified_receipt(
    tmp_path: Path,
) -> None:
    app = _create_desktop_test_app(tmp_path)
    leaked_secret = "sk-proj-desktopKillSwitchSecret99887766"

    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)
        node_id, node_tok = _pair_node(client, app)

        enable_res = client.put(
            "/api/v1/owner/desktop/config",
            headers=owner_headers,
            json={"enabled": True, "allowed_apps": ["Notepad"]},
        )
        assert enable_res.status_code == 200

        with client.websocket_connect(
            "/api/v1/desktop-node/ws",
            headers={"Authorization": f"Bearer {node_tok}"},
        ) as ws:
            thread, kills = _start_probe_node_simulator(ws)
            probe_res = client.post("/api/v1/owner/desktop/test", headers=owner_headers)
            assert probe_res.status_code == 200
            assert probe_res.json()["ok"] is True

            kill_res = client.post(
                "/api/v1/owner/desktop/kill-switch",
                headers=owner_headers,
                json={"reason": f"Emergency halt {leaked_secret}"},
            )
            assert kill_res.status_code == 200
            assert leaked_secret not in kill_res.text
            body = kill_res.json()
            assert body["ok"] is True
            assert body["was_running"] is True
            assert body["disconnected_nodes"] == [node_id]
            assert body["last_kill_switch_at"]
            assert body["receipt_hash"]
            assert body["status"]["enabled"] is False
            assert body["status"]["online_node_count"] == 0
            assert body["status"]["last_kill_switch_at"] == body["last_kill_switch_at"]
            thread.join(timeout=3.0)
            assert len(kills) == 1
            assert kills[0]["type"] == "kill_switch"
            assert app.state.desktop_node_hub.is_running is False

        rec_res = client.get("/api/v1/owner/receipts", headers=owner_headers)
        assert rec_res.status_code == 200
        assert leaked_secret not in rec_res.text
        rec_body = rec_res.json()
        assert rec_body["verification"]["valid"] is True
        owner_admin_tools = {
            r["tool_name"]
            for r in rec_body["receipts"]
            if r.get("type") == "owner.admin.v1"
        }
        assert "update_desktop_automation_config" in owner_admin_tools
        assert "desktop_kill_switch" in owner_admin_tools

        raw_ledger = (tmp_path / "data" / "audit_receipts.jsonl").read_text(encoding="utf-8")
        assert leaked_secret not in raw_ledger
        assert node_tok not in raw_ledger


def test_owner_console_desktop_ui_contract_docs_and_js_syntax(tmp_path: Path) -> None:
    app = _create_desktop_test_app(tmp_path)
    repo_root = Path(__file__).resolve().parent.parent

    with TestClient(app) as client:
        html_res = client.get("/ui/")
        js_res = client.get("/ui/app.js")
        css_res = client.get("/ui/styles.css")
        assert html_res.status_code == 200
        assert js_res.status_code == 200
        assert css_res.status_code == 200

        html_text = html_res.text
        js_text = js_res.text
        css_text = css_res.text

        assert 'data-tab="desktop"' in html_text
        assert 'id="tab-desktop"' in html_text
        for required_id in (
            "desk-refresh-btn",
            "desk-enabled-badge",
            "desk-binary-badge",
            "desk-process-badge",
            "desk-tool-counts",
            "desk-policy-badges",
            "desk-meta",
            "desk-binary-error",
            "desk-test-btn",
            "desk-kill-switch-btn",
            "desk-action-feedback",
            "desk-test-result",
            "desk-config-form",
            "desk-enabled-checkbox",
            "desk-allowed-apps",
            "desk-binary-path",
            "desk-save-config-btn",
            "desk-config-feedback",
            "desk-install-cmd",
            "desk-copy-install-btn",
        ):
            assert f'id="{required_id}"' in html_text, f"Missing UI element id={required_id}"

        for label in (
            "Điều khiển máy tính",
            "Tắt mặc định",
            "Chỉ Owner",
            "Quan sát: LOW + Taint Lock",
            "Thao tác: HIGH Approval Request",
            "4 công cụ quan sát",
            "7 công cụ thao tác",
            "Kiểm tra agent-desktop",
            "Ngắt khẩn cấp (Kill Switch)",
            "Lưu cấu hình",
            "npm install -g agent-desktop",
            "Windows (UI Automation)",
            "macOS (Accessibility)",
            "Linux (AT-SPI)",
            "docs/DESKTOP_AUTOMATION_GUIDE.md",
        ):
            assert label in html_text, f"Missing label in UI: {label}"

        for expected_js in (
            'if (tabName === "desktop") await loadDesktopTab();',
            "bindDesktopEvents();",
            "/api/v1/owner/desktop/status",
            "/api/v1/owner/desktop/config",
            "/api/v1/owner/desktop/test",
            "/api/v1/owner/desktop/kill-switch",
            "renderDesktopStatus",
            "renderDesktopTestResult",
            'dataset.dirty !== "1"',
        ):
            assert expected_js in js_text, f"Missing JS wiring: {expected_js}"

        desk_js_match = re.search(
            r"/\* ---------------- 12\. DESKTOP AUTOMATION.*?function bindDesktopEvents\(\)",
            js_text,
            flags=re.DOTALL,
        )
        assert desk_js_match is not None
        desk_js = desk_js_match.group(0)
        assert "desktopUiState" not in desk_js
        assert "Binary: Chưa cài" in desk_js
        assert "Binary & Driver OS: Sẵn sàng" in desk_js
        assert "Driver OS lỗi" in desk_js
        assert "Binary: Sẵn sàng (chưa kiểm tra driver)" in desk_js
        assert desk_js.count("escapeHtml(") >= 6
        for fn_name in ("renderDesktopStatus", "renderDesktopTestResult"):
            fn_m = re.search(
                rf"function {fn_name}\(.*?\r?\n\}}\r?\n",
                desk_js,
                flags=re.DOTALL,
            )
            assert fn_m is not None, f"Could not extract {fn_name}"
            fn_body = fn_m.group(0)
            assert "escapeHtml(" in fn_body, f"{fn_name} must escape HTML output"

        assert ".btn-kill-switch" in css_text

        m = re.search(
            r'<section id="tab-desktop".*?</section>',
            html_text,
            flags=re.DOTALL,
        )
        assert m is not None
        desk_section_lower = m.group(0).lower()
        for avoided in (
            "admin ui",
            "admin panel",
            "backoffice",
            "dashboard",
            "superuser",
            "confirmation popup",
            "firewall",
        ):
            assert avoided not in desk_section_lower, f"Avoided glossary term found: {avoided}"

    guide_path = repo_root / "docs" / "DESKTOP_AUTOMATION_GUIDE.md"
    home_guide_path = repo_root / "docs" / "HOME_NODE_GUIDE.md"
    assert guide_path.is_file()
    guide_text = guide_path.read_text(encoding="utf-8")
    for required_doc_term in (
        "npm install -g agent-desktop",
        "UI Automation",
        "Accessibility",
        "AT-SPI",
        "Kiểm tra agent-desktop",
        "app allowlist",
        "Owner Console",
        "Approval Request",
        "Taint Lock",
        "Kill Switch",
        "Shared Room",
        "Scheduled Routine",
    ):
        assert required_doc_term in guide_text, f"Missing setup guide detail: {required_doc_term}"
    assert "DESKTOP_AUTOMATION_GUIDE.md" in home_guide_path.read_text(encoding="utf-8")

    node_bin = shutil.which("node")
    assert node_bin is not None, "node executable is required to validate ui/app.js syntax"
    proc = subprocess.run(
        [node_bin, "--check", str(repo_root / "ui" / "app.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node --check ui/app.js failed: {proc.stderr}"

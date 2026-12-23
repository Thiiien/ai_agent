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
            ("POST", "/api/v1/owner/desktop/nodes/pairing-code", {"node_name": "Work PC"}),
            ("GET", "/api/v1/owner/desktop/nodes", None),
            ("POST", "/api/v1/owner/desktop/test", None),
            ("POST", "/api/v1/owner/desktop/nodes/dnode_missing/test", None),
            ("DELETE", "/api/v1/owner/desktop/nodes/dnode_missing", None),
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
        assert body["full_control_mode"] is True
        assert body["online_node_count"] == 0
        assert body["paired_node_count"] == 0
        assert body["nodes"] == []
        assert len(body["curated_observation_tools"]) == 5
        assert "desktop_screenshot" in body["curated_observation_tools"]
        assert len(body["curated_action_tools"]) == 7
        assert body["observation_risk_tier"] == "low"
        assert body["action_risk_tier"] == "high"
        assert body["owner_only"] is True
        assert body["taint_lock"] is True

        nodes_res = client.get("/api/v1/owner/desktop/nodes", headers=owner_headers)
        assert nodes_res.status_code == 200
        assert nodes_res.json() == {"nodes": [], "online_count": 0, "paired_count": 0}


def test_desktop_node_pairing_listing_per_node_probe_kill_switch_revoke_and_receipts(
    tmp_path: Path,
) -> None:
    app = _create_desktop_test_app(tmp_path)

    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)

        # Validation on pairing code TTL bounds (60..1800) and clean node_name
        assert (
            client.post(
                "/api/v1/owner/desktop/nodes/pairing-code",
                headers=owner_headers,
                json={"ttl_seconds": 30},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/owner/desktop/nodes/pairing-code",
                headers=owner_headers,
                json={"ttl_seconds": 3600},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/owner/desktop/nodes/pairing-code",
                headers=owner_headers,
                json={"node_name": "Bad\x00PC"},
            ).status_code
            == 400
        )

        # Unknown / invalid node_id checks on per-node test & revoke
        assert (
            client.post(
                "/api/v1/owner/desktop/nodes/dnode_unknown/test",
                headers=owner_headers,
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/v1/owner/desktop/nodes/bad!id/test",
                headers=owner_headers,
            ).status_code
            == 400
        )
        assert (
            client.delete(
                "/api/v1/owner/desktop/nodes/dnode_unknown",
                headers=owner_headers,
            ).status_code
            == 404
        )

        # 1. Mint one-time pairing code via Owner API
        mint_1 = client.post(
            "/api/v1/owner/desktop/nodes/pairing-code",
            headers={**owner_headers, "Host": "192.168.1.50:8001"},
            json={"node_name": "Studio PC", "ttl_seconds": 600},
        )
        assert mint_1.status_code == 200
        m1 = mint_1.json()
        pair_code_1 = m1["code"]
        assert pair_code_1.startswith("agdn_pair_")
        assert m1["expires_at"]
        assert m1["node_name"] == "Studio PC"
        assert m1["install_command"] == "python -m desktop_node.installer"
        assert "python -m desktop_node" in m1["pair_command"]
        assert "--server http://192.168.1.50:8001" in m1["pair_command"]
        assert f"--pair-code {pair_code_1}" in m1["pair_command"]
        assert '--name "Studio PC"' in m1["pair_command"]
        assert "--install-binary" in m1["pair_command"]

        # Mint a second PC with default body to test multi-node isolation during per-node kill switch
        mint_2 = client.post(
            "/api/v1/owner/desktop/nodes/pairing-code",
            headers=owner_headers,
            json={"node_name": "Laptop PC"},
        )
        assert mint_2.status_code == 200
        pair_code_2 = mint_2.json()["code"]

        # 2. Exchange pairing codes for per-PC tokens
        ex1 = client.post(
            "/api/v1/desktop-node/pair",
            json={"code": pair_code_1, "hostname": "studio-win11", "platform": "windows"},
        )
        assert ex1.status_code == 200
        node1_id = ex1.json()["node_id"]
        node1_tok = ex1.json()["node_token"]

        ex2 = client.post(
            "/api/v1/desktop-node/pair",
            json={"code": pair_code_2, "hostname": "macbook-pro", "platform": "darwin"},
        )
        assert ex2.status_code == 200
        node2_id = ex2.json()["node_id"]
        node2_tok = ex2.json()["node_token"]

        # Enable automation so we can verify per-node Kill Switch does NOT disable global enabled
        cfg_res = client.put(
            "/api/v1/owner/desktop/config",
            headers=owner_headers,
            json={"enabled": True, "allowed_apps": ["Notepad"]},
        )
        assert cfg_res.status_code == 200

        # 3. Connect both PCs over WebSocket
        with (
            client.websocket_connect(
                "/api/v1/desktop-node/ws",
                headers={"Authorization": f"Bearer {node1_tok}"},
            ) as ws1,
            client.websocket_connect(
                "/api/v1/desktop-node/ws",
                headers={"Authorization": f"Bearer {node2_tok}"},
            ) as ws2,
        ):
            t1, kills1 = _start_probe_node_simulator(ws1)
            t2, kills2 = _start_probe_node_simulator(
                ws2,
                probe_response={
                    "ok": True,
                    "binary_available": True,
                    "binary_configured": "agent-desktop",
                    "binary_resolved": "/opt/agent-desktop",
                    "driver_healthy": True,
                    "status": {"healthy": True, "driver": "ax"},
                    "error": None,
                    "hostname": "macbook-pro",
                    "platform": "darwin",
                    "process_running": True,
                    "process_pid": 5151,
                },
            )

            # GET /nodes merges live online status and NEVER leaks token_hash or raw tokens
            list_res = client.get("/api/v1/owner/desktop/nodes", headers=owner_headers)
            assert list_res.status_code == 200
            for forbidden in ("token_hash", "code_hash", node1_tok, node2_tok, pair_code_1, pair_code_2):
                assert forbidden not in list_res.text
            listed = list_res.json()
            assert listed["paired_count"] == 2
            assert listed["online_count"] == 2
            by_id = {n["node_id"]: n for n in listed["nodes"]}
            assert by_id[node1_id]["online"] is True
            assert by_id[node1_id]["name"] == "Studio PC"
            assert by_id[node1_id]["hostname"] == "studio-win11"
            assert by_id[node2_id]["online"] is True
            assert by_id[node2_id]["platform"] == "darwin"

            # GET /status also never leaks secrets
            st_res = client.get("/api/v1/owner/desktop/status", headers=owner_headers)
            assert st_res.status_code == 200
            for forbidden in ("token_hash", node1_tok, node2_tok, pair_code_1, pair_code_2):
                assert forbidden not in st_res.text
            assert st_res.json()["online_node_count"] == 2
            assert st_res.json()["paired_node_count"] == 2

            # 4. Per-node remote probe via POST /nodes/{id}/test
            probe1 = client.post(
                f"/api/v1/owner/desktop/nodes/{node1_id}/test",
                headers=owner_headers,
            )
            assert probe1.status_code == 200
            p1 = probe1.json()
            assert p1["ok"] is True
            assert p1["node_id"] == node1_id
            assert p1["online"] is True
            assert p1["binary_available"] is True
            assert p1["driver_healthy"] is True
            assert p1["driver_error"] is None
            assert p1["detail"]

            # 5. Per-node Kill Switch disconnects ONLY node1 while node2 stays online & enabled stays True
            ks_node1 = client.post(
                "/api/v1/owner/desktop/kill-switch",
                headers=owner_headers,
                json={"node_id": node1_id, "reason": "halt studio pc"},
            )
            assert ks_node1.status_code == 200
            ks_body = ks_node1.json()
            assert ks_body["ok"] is True
            assert ks_body["scope"] == "node"
            assert ks_body["node_id"] == node1_id
            assert ks_body["disconnected_nodes"] == [node1_id]
            assert ks_body["status"]["enabled"] is True
            assert ks_body["status"]["online_node_count"] == 1
            t1.join(timeout=3.0)
            assert len(kills1) == 1
            assert kills1[0]["type"] == "kill_switch"
            assert kills1[0]["scope"] == "node"
            assert len(kills2) == 0

            # Node2 still probes healthy!
            probe2 = client.post(
                f"/api/v1/owner/desktop/nodes/{node2_id}/test",
                headers=owner_headers,
            )
            assert probe2.status_code == 200
            assert probe2.json()["ok"] is True
            assert probe2.json()["node_id"] == node2_id

            # 6. DELETE /nodes/{node2_id} revokes node2, sends remote kill_switch with revoked=True, cancels approvals
            pending_appr = asyncio.run(
                app.state.approval_store.create_pending(
                    session_id="s_rev_1",
                    user_id="owner",
                    tool_name="desktop_click",
                    arguments={"ref": "@s1:e1", "app": "Notepad", "node_id": node2_id},
                    risk_tier="high",
                    requires_owner=True,
                )
            )
            rev_res = client.delete(
                f"/api/v1/owner/desktop/nodes/{node2_id}",
                headers=owner_headers,
            )
            assert rev_res.status_code == 200
            rev_body = rev_res.json()
            assert rev_body["ok"] is True
            assert rev_body["revoked"] is True
            assert rev_body["node_id"] == node2_id
            assert rev_body["was_connected"] is True
            assert rev_body["cancelled_approvals"] == 1
            assert rev_body["receipt_hash"]
            assert rev_body["node"]["status"] == "revoked"
            assert rev_body["node"]["online"] is False
            t2.join(timeout=3.0)
            assert len(kills2) == 1
            assert kills2[0]["type"] == "kill_switch"
            assert kills2[0].get("revoked") is True

            stored_appr = asyncio.run(app.state.approval_store.get_by_id(pending_appr.approval_id))
            assert stored_appr is not None and stored_appr["status"] == "cancelled"

        # Revoked node2 cannot reconnect via WebSocket
        rejected = False
        try:
            with client.websocket_connect(
                "/api/v1/desktop-node/ws",
                headers={"Authorization": f"Bearer {node2_tok}"},
            ):
                pass
        except Exception:  # noqa: BLE001
            rejected = True
        assert rejected, "Revoked Desktop Node must be rejected on WebSocket reconnect"

        # 7. Verify Ed25519 Receipt chain & zero secret leakage
        rec_res = client.get("/api/v1/owner/receipts", headers=owner_headers)
        assert rec_res.status_code == 200
        for secret in (pair_code_1, pair_code_2, node1_tok, node2_tok):
            assert secret not in rec_res.text
        rec_body = rec_res.json()
        assert rec_body["verification"]["valid"] is True
        admin_tools = {
            r["tool_name"]
            for r in rec_body["receipts"]
            if r.get("type") == "owner.admin.v1"
        }
        assert "create_desktop_node_pairing_code" in admin_tools
        assert "pair_desktop_node" in admin_tools
        assert "desktop_kill_switch" in admin_tools
        assert "revoke_desktop_node" in admin_tools

        raw_ledger = (tmp_path / "data" / "audit_receipts.jsonl").read_text(encoding="utf-8")
        for secret in (pair_code_1, pair_code_2, node1_tok, node2_tok, "token_hash", "code_hash"):
            assert secret not in raw_ledger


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
        assert cfg_body["full_control_mode"] is False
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
            assert dis_body["full_control_mode"] is False

            # Clearing allowed_apps switches cleanly back to full_control_mode=True
            fc_res = client.put(
                "/api/v1/owner/desktop/config",
                headers=owner_headers,
                json={"enabled": True, "allowed_apps": []},
            )
            assert fc_res.status_code == 200
            assert fc_res.json()["allowed_apps"] == []
            assert fc_res.json()["full_control_mode"] is True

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
            "desk-nodes-badge",
            "desk-nodes-summary",
            "desk-binary-badge",
            "desk-tool-counts",
            "desk-policy-badges",
            "desk-policy-mode-badge",
            "desk-meta",
            "desk-binary-error",
            "desk-test-btn",
            "desk-kill-switch-btn",
            "desk-action-feedback",
            "desk-test-result",
            "desk-nodes-tbody",
            "desk-pair-name",
            "desk-pair-btn",
            "desk-pair-feedback",
            "desk-pair-result",
            "desk-pair-code",
            "desk-pair-expires",
            "desk-pair-cmd",
            "desk-pair-copy-btn",
            "desk-config-form",
            "desk-enabled-checkbox",
            "desk-allowed-apps",
            "desk-save-config-btn",
            "desk-config-feedback",
            "desk-install-cmd",
            "desk-copy-install-btn",
        ):
            assert f'id="{required_id}"' in html_text, f"Missing UI element id={required_id}"

        assert 'aria-label="Tên gợi nhớ PC (tùy chọn)"' in html_text

        for label in (
            "Điều khiển máy tính",
            "Tắt mặc định",
            "Chỉ Owner",
            "Quan sát: LOW + Taint Lock",
            "Thao tác: HIGH Approval Request",
            "Để trống = Toàn quyền điều khiển mọi ứng dụng trên PC",
            "Nhập danh sách app (tùy chọn)",
            "4 công cụ quan sát",
            "7 công cụ thao tác",
            "Kiểm tra agent-desktop",
            "Ngắt khẩn cấp (Kill Switch)",
            "Ghép nối PC mới",
            "Tạo mã ghép nối PC",
            "Danh sách PC đã ghép nối",
            "Lưu cấu hình",
            "python -m desktop_node.installer",
            "python -m desktop_node",
            "không cần Node.js",
            "Windows (UI Automation)",
            "macOS (Accessibility)",
            "Linux (AT-SPI)",
            "docs/DESKTOP_AUTOMATION_GUIDE.md",
        ):
            assert label in html_text, f"Missing label in UI: {label}"
        assert "npm install -g agent-desktop" not in html_text

        for expected_js in (
            'if (tabName === "desktop") await loadDesktopTab();',
            "bindDesktopEvents();",
            "/api/v1/owner/desktop/status",
            "/api/v1/owner/desktop/nodes",
            "/api/v1/owner/desktop/nodes/pairing-code",
            "/api/v1/owner/desktop/config",
            "/api/v1/owner/desktop/test",
            "/api/v1/owner/desktop/kill-switch",
            "renderDesktopNodes",
            "renderDesktopPairingCode",
            "renderDesktopStatus",
            "renderDesktopTestResult",
            "full_control_mode",
            "Toàn quyền mọi ứng dụng",
            'dataset.dirty !== "1"',
            'data-desk-action="test"',
            'data-desk-action="kill"',
            'data-desk-action="revoke"',
            'method: "DELETE"',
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
        assert desk_js.count("escapeHtml(") >= 10
        for fn_name in ("renderDesktopNodes", "renderDesktopStatus", "renderDesktopTestResult"):
            fn_m = re.search(
                rf"function {fn_name}\(.*?\r?\n\}}\r?\n",
                desk_js,
                flags=re.DOTALL,
            )
            assert fn_m is not None, f"Could not extract {fn_name}"
            fn_body = fn_m.group(0)
            assert "escapeHtml(" in fn_body, f"{fn_name} must escape HTML output"

        assert ".btn-kill-switch" in css_text
        assert ".desktop-pair-box" in css_text
        assert ".desktop-node-actions" in css_text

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
        "python -m desktop_node.installer",
        "v1.4.1",
        "SHA-256",
        "checksums.txt",
        "python -m desktop_node",
        "--pair-code",
        "--install-binary",
        "Desktop Node",
        "Home Node",
        "UI Automation",
        "Accessibility",
        "AT-SPI",
        "Kiểm tra",
        "app allowlist",
        "Toàn quyền điều khiển mọi ứng dụng trên PC",
        "Owner Console",
        "Approval Request",
        "Taint Lock",
        "Thu hồi",
        "Revoke",
        "Kill Switch",
        "Shared Room",
        "Scheduled Routine",
    ):
        assert required_doc_term in guide_text, f"Missing setup guide detail: {required_doc_term}"
    assert "npm install -g agent-desktop" not in guide_text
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


def test_pair_command_prevents_shell_injection_in_node_name_and_host_header(tmp_path: Path) -> None:
    app = _create_desktop_test_app(tmp_path)

    with TestClient(app) as client:
        owner_headers, _ = _bootstrap_owner_and_alice(client)

        # 1. Shell-injection node_name: omit --name from pair_command, while keeping stored name on exchange.
        evil_name = 'PC"; calc; #'
        mint_evil = client.post(
            "/api/v1/owner/desktop/nodes/pairing-code",
            headers={**owner_headers, "Host": "192.168.1.50:8001"},
            json={"node_name": evil_name, "ttl_seconds": 300},
        )
        assert mint_evil.status_code == 200
        body_evil = mint_evil.json()
        cmd = body_evil["pair_command"]
        assert "--name" not in cmd
        assert "calc" not in cmd
        assert ";" not in cmd
        assert '"' not in cmd
        assert "--server http://192.168.1.50:8001" in cmd
        assert f"--pair-code {body_evil['code']}" in cmd
        assert "--install-binary" in cmd

        ex = client.post(
            "/api/v1/desktop-node/pair",
            json={"code": body_evil["code"], "hostname": "safe-host", "platform": "windows"},
        )
        assert ex.status_code == 200
        assert ex.json()["name"] == evil_name

        # 2. Untrusted Host / X-Forwarded-Host header with shell metacharacters falls back to http://127.0.0.1:8001.
        for bad_host in (
            "evil.local; calc",
            'evil.local" && whoami',
            "evil.local$(id):8001",
            "evil.local|nc:8001",
        ):
            mint_host = client.post(
                "/api/v1/owner/desktop/nodes/pairing-code",
                headers={**owner_headers, "X-Forwarded-Host": bad_host},
                json={"node_name": "Clean PC"},
            )
            assert mint_host.status_code == 200
            h_cmd = mint_host.json()["pair_command"]
            assert "--server http://127.0.0.1:8001 " in h_cmd
            assert "evil.local" not in h_cmd
            assert '--name "Clean PC"' in h_cmd


def test_desktop_screenshot_endpoint_direct_owner_only_and_validation(tmp_path: Path) -> None:
    import base64
    from app.desktop.node_hub import persist_desktop_screenshot

    app = _create_desktop_test_app(tmp_path)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    b64_png = base64.b64encode(png_bytes).decode("ascii")

    with TestClient(app) as client:
        owner_headers, alice_headers = _bootstrap_owner_and_alice(client)
        impersonated_headers = {**owner_headers, "X-Act-As-User": "alice"}

        shots_dir = tmp_path / "data" / "desktop_screenshots"
        saved = persist_desktop_screenshot(
            {
                "image_base64": b64_png,
                "mime_type": "image/png",
                "metadata": {"ok": True, "data": {"width": 1920, "height": 1080}},
            },
            shots_dir,
            max_files=3,
        )
        assert saved["format"] == "png"
        assert saved["width"] == 1920
        assert saved["height"] == 1080
        assert saved["bytes"] == len(png_bytes)
        assert "image_base64" not in saved
        shot_url = saved["screenshot_url"]
        assert shot_url.startswith("/api/v1/owner/desktop/screenshots/dshot_")
        assert shot_url.endswith(".png")

        # 1. Auth boundary: direct Owner only (401 unauth, 403 non-Owner, 403 impersonated)
        assert client.get(shot_url).status_code == 401
        assert client.get(shot_url, headers=alice_headers).status_code == 403
        assert client.get(shot_url, headers=impersonated_headers).status_code == 403

        # 2. Direct Owner receives exact PNG bytes with no-store & nosniff headers
        ok_resp = client.get(shot_url, headers=owner_headers)
        assert ok_resp.status_code == 200
        assert ok_resp.headers["content-type"].startswith("image/png")
        assert ok_resp.headers.get("cache-control") == "no-store"
        assert ok_resp.headers.get("x-content-type-options") == "nosniff"
        assert ok_resp.content == png_bytes

        # 3. Bad IDs / traversal rejected with 400; missing valid-format ID returns 404
        assert client.get("/api/v1/owner/desktop/screenshots/not_valid.png", headers=owner_headers).status_code == 400
        assert client.get("/api/v1/owner/desktop/screenshots/dshot_000000000000.png", headers=owner_headers).status_code == 404

        # 4. Reject non-PNG payloads fail-closed & prune old captures beyond max_files
        import pytest
        from app.desktop.guards import DesktopError

        with pytest.raises(DesktopError, match="valid PNG"):
            persist_desktop_screenshot(
                {"image_base64": base64.b64encode(b"NOT_A_PNG_PAYLOAD").decode("ascii")},
                shots_dir,
            )
        for _ in range(4):
            persist_desktop_screenshot({"image_base64": b64_png}, shots_dir, max_files=3)
        assert len(list(shots_dir.glob("dshot_*.png"))) == 3

        # 5. UI chat screenshot renderer is wired strictly to the Owner screenshot endpoint
        app_js = (Path(__file__).resolve().parents[1] / "ui" / "app.js").read_text(encoding="utf-8")
        assert "DESKTOP_SCREENSHOT_TOKEN_RE" in app_js
        assert "loadAuthenticatedScreenshot" in app_js
        assert "/api\\/v1\\/owner\\/desktop\\/screenshots\\/dshot_" in app_js

        # 6. Small-LLM safeguard appends screenshot markdown when desktop_screenshot ran and reply omitted URL
        from types import SimpleNamespace
        from app.api.routes_chat import _missing_desktop_screenshot_markdown

        fake_session = SimpleNamespace(
            state={
                "in_memory": {
                    "messages": [
                        SimpleNamespace(
                            role="tool",
                            contents=[SimpleNamespace(result=f"Ảnh: ![Ảnh chụp màn hình]({shot_url})")],
                        )
                    ]
                }
            }
        )
        fake_gate = SimpleNamespace(
            calls=[SimpleNamespace(tool_name="desktop_screenshot", outcome="executed")]
        )
        assert _missing_desktop_screenshot_markdown(fake_session, fake_gate, "Đã chụp xong.") == (
            f"\n\n![Ảnh chụp màn hình]({shot_url})"
        )
        assert _missing_desktop_screenshot_markdown(fake_session, fake_gate, f"Xem ảnh {shot_url}") == ""

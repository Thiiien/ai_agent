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


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.2, 0.4, 0.6] for _ in texts]


def _build_scripted_chat_client() -> OpenAIChatCompletionClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        msgs: list[dict[str, Any]] = body.get("messages", [])
        last = msgs[-1]

        if last.get("role") == "user" and "ghi chú" in str(last.get("content", "")).lower():
            return httpx.Response(
                200,
                json={
                    "id": "c-tool",
                    "object": "chat.completion",
                    "created": 1700000500,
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
                                        "id": "call_note_1",
                                        "type": "function",
                                        "function": {
                                            "name": "write_personal_note",
                                            "arguments": json.dumps(
                                                {
                                                    "filename": "imp_test.md",
                                                    "content": "Ghi chú từ phiên giả lập",
                                                    "append": False,
                                                }
                                            ),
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
                "id": "c-done",
                "object": "chat.completion",
                "created": 1700000501,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Đã hoàn tất thao tác kiểm thử."},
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


def test_owner_console_ui_bootstrap_impersonation_governance_and_db_inspector(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    uploads_dir = data_dir / "knowledge_uploads"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
        ALLOWED_INGEST_DIRS=str(uploads_dir),
    )
    chroma_client = chromadb.PersistentClient(path=str(tmp_path / "chroma_console"))
    app = create_app(
        settings=settings,
        chat_client=_build_scripted_chat_client(),
        chroma_client=chroma_client,
        embed_fn=_const_embed,
    )

    with TestClient(app) as client:
        # 1. Static Owner Console assets served at / and /ui/ (including unified model + cutoff form)
        r_root = client.get("/", follow_redirects=False)
        assert r_root.status_code in (302, 307)
        assert r_root.headers["location"] == "/ui/"
        ui_html = client.get("/ui/").text
        assert "Owner Console" in ui_html
        assert 'id="switch-model-form"' in ui_html
        assert 'id="model-cutoff-input"' in ui_html
        assert client.get("/ui/styles.css").status_code == 200
        ui_js = client.get("/ui/app.js").text
        assert "model-cutoff-input" in ui_js
        assert "knowledge_cutoff" in ui_js

        # 2. First-time Owner setup & automatic Bearer token enforcement
        st0 = client.get("/api/v1/owner/auth/status").json()
        assert st0["configured"] is False

        setup_res = client.post("/api/v1/owner/auth/setup", json={})
        assert setup_res.status_code == 200
        owner_token = setup_res.json()["token"]
        assert owner_token.startswith("ag_")

        # Second setup attempt is rejected with 409 Conflict
        assert client.post("/api/v1/owner/auth/setup", json={}).status_code == 409

        # Anonymous /api/v1/* calls are now locked down (401)
        assert client.get("/api/v1/sessions").status_code == 401
        assert client.post("/api/v1/chat", json={"message": "Xin chào"}).status_code == 401

        owner_headers = {"Authorization": f"Bearer {owner_token}"}
        login_res = client.post("/api/v1/owner/auth/login", json={"token": owner_token})
        assert login_res.status_code == 200

        # 3. Owner creates user 'alice'; 'alice' cannot use X-Act-As-User (403 + denied receipt)
        c_alice = client.post(
            "/api/v1/owner/users",
            headers=owner_headers,
            json={"user_id": "alice", "display_name": "Alice"},
        )
        assert c_alice.status_code == 201
        alice_token = c_alice.json()["token"]
        alice_headers = {"Authorization": f"Bearer {alice_token}"}

        spoof = client.get(
            "/api/v1/sessions",
            headers={**alice_headers, "X-Act-As-User": "owner"},
        )
        assert spoof.status_code == 403

        # 4. Upload doc & mutate Access Policy dynamically (SQLite + ChromaDB sync)
        up1 = client.post(
            "/api/v1/knowledge/upload",
            headers=owner_headers,
            files={"file": ("secret_plan.md", b"# Secret\nMa bi mat OWN_SECRET_555", "text/markdown")},
            data={"visibility": "private", "allowed_users": ""},
        )
        assert up1.status_code == 200
        doc_id = up1.json()["documents"][0]["doc_id"]

        # Impersonating alice cannot find private owner doc
        s_blocked = client.post(
            "/api/v1/knowledge/search",
            headers={**owner_headers, "X-Act-As-User": "alice"},
            json={"query": "OWN_SECRET_555"},
        )
        assert s_blocked.status_code == 200
        assert s_blocked.json()["hits"] == []

        # Owner updates Access Policy to restricted -> alice
        patch_pol = client.patch(
            f"/api/v1/owner/knowledge/documents/{doc_id}",
            headers=owner_headers,
            json={"visibility": "restricted", "allowed_users": ["alice"]},
        )
        assert patch_pol.status_code == 200
        assert patch_pol.json()["visibility"] == "restricted"

        # Now impersonating alice finds the document!
        s_allowed = client.post(
            "/api/v1/knowledge/search",
            headers={**owner_headers, "X-Act-As-User": "alice"},
            json={"query": "OWN_SECRET_555"},
        )
        assert len(s_allowed.json()["hits"]) == 1

        # 5. Impersonated chat writes to alice's sandbox and stamps impersonated_by='owner' on Receipt
        chat_imp = client.post(
            "/api/v1/chat",
            headers={**owner_headers, "X-Act-As-User": "alice"},
            json={"message": "Hãy tạo ghi chú kiểm thử giúp tôi", "session_id": "alice_imp_1"},
        )
        assert chat_imp.status_code == 200
        assert (sandbox_dir / "alice" / "imp_test.md").is_file()
        assert not (sandbox_dir / "owner" / "imp_test.md").exists()

        # Sandbox Note policy is immutable via knowledge policy endpoint
        all_docs = client.get("/api/v1/owner/knowledge/documents", headers=owner_headers).json()
        sandbox_doc = next(d for d in all_docs if d["is_sandbox_note"])
        bad_patch = client.patch(
            f"/api/v1/owner/knowledge/documents/{sandbox_doc['doc_id']}",
            headers=owner_headers,
            json={"visibility": "public", "allowed_users": []},
        )
        assert bad_patch.status_code == 400

        # Inspect user data & sandbox file preview (plus block path traversal)
        u_data = client.get("/api/v1/owner/users/alice/data", headers=owner_headers).json()
        assert any(f["path"] == "imp_test.md" for f in u_data["sandbox_files"])
        f_prev = client.get(
            "/api/v1/owner/users/alice/sandbox-file",
            headers=owner_headers,
            params={"path": "imp_test.md"},
        )
        assert f_prev.status_code == 200
        assert "Ghi chú từ phiên giả lập" in f_prev.json()["content"]
        assert (
            client.get(
                "/api/v1/owner/users/alice/sandbox-file",
                headers=owner_headers,
                params={"path": "../../.env"},
            ).status_code
            == 403
        )

        # Cross-user sessions visible to Owner
        all_sess = client.get("/api/v1/owner/sessions", headers=owner_headers).json()
        assert any(s["session_id"] == "alice_imp_1" and s["user_id"] == "alice" for s in all_sess)

        # 6. Model hot-swap blocks embedding model bge-m3 and allows chat model switch
        assert (
            client.post(
                "/api/v1/owner/models/select",
                headers=owner_headers,
                json={"model_id": "bge-m3:latest"},
            ).status_code
            == 400
        )
        sw = client.post(
            "/api/v1/owner/models/select",
            headers=owner_headers,
            json={"model_id": "qwen2.5:3b", "knowledge_cutoff": "06/2025"},
        )
        assert sw.status_code == 200
        assert sw.json()["active_chat_model"] == "qwen2.5:3b"
        assert sw.json()["model_knowledge_cutoff"] == "06/2025"
        models_after = client.get("/api/v1/owner/models", headers=owner_headers).json()
        assert models_after["active_chat_model"] == "qwen2.5:3b"
        assert models_after["model_knowledge_cutoff"] == "06/2025"

        # 7. Audit receipt chain valid & impersonated_by recorded
        rec_res = client.get("/api/v1/owner/receipts", headers=owner_headers).json()
        assert rec_res["verification"]["valid"] is True
        assert any(
            r.get("user_id") == "alice"
            and r.get("tool_name") == "write_personal_note"
            and r.get("impersonated_by") == "owner"
            for r in rec_res["receipts"]
        )

        # 8. Read-only Database Inspector masks token_hash and blocks unknown tables
        tables_meta = client.get("/api/v1/owner/db/tables", headers=owner_headers).json()
        assert any(t["table"] == "users" for t in tables_meta["tables"])

        users_rows = client.get("/api/v1/owner/db/tables/users", headers=owner_headers).json()
        assert users_rows["total"] >= 2
        for row in users_rows["rows"]:
            assert row["token_hash"] in ("[SHA-256 MASKED]", "")

        assert (
            client.get("/api/v1/owner/db/tables/sqlite_master", headers=owner_headers).status_code
            == 400
        )

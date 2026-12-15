from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import chromadb
import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.core.llm_client import embed_texts
from app.main import create_app


def _make_mock_embed_transport(
    dim: int,
    calls_log: list[tuple[str, list[str]]],
) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        payload = json.loads(request.content.decode("utf-8"))
        model_id = str(payload["model"])
        inputs = [str(x) for x in payload["input"]]
        calls_log.append((model_id, inputs))
        data = []
        for idx, text in enumerate(inputs):
            low = text.lower()
            vec = [0.01] * dim
            if any(k in low for k in ("lương", "salary", "compensation", "thu nhập", "9876", "9999")):
                vec[0] = 1.0
            elif any(k in low for k in ("nhánh", "branch", "git", "quy ước")):
                vec[min(1, dim - 1)] = 1.0
            elif any(k in low for k in ("nhật ký", "journal", "diary")):
                if dim >= 4:
                    vec[3] = 1.0
                else:
                    vec[0] = 0.72
                    vec[2] = 0.72
            else:
                vec[min(2, dim - 1)] = 1.0
            data.append({"index": idx, "embedding": vec})
        return httpx.Response(200, json={"data": data})

    return httpx.MockTransport(_handler)


def test_default_bge_m3_preserves_legacy_collection_and_custom_model_isolates_collection(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    uploads = data_dir / "knowledge_uploads"
    uploads.mkdir(parents=True)
    doc_a = uploads / "handbook.md"
    doc_a.write_text("# Sổ tay\nMức lương cơ sở nội bộ là 9876.", encoding="utf-8")
    doc_b = uploads / "coding.md"
    doc_b.write_text("# Git Standard\nUse feature/branch-name for every pull request.", encoding="utf-8")

    chroma_dir = tmp_path / "chroma_store"
    calls_3d: list[tuple[str, list[str]]] = []

    # 1. Boot with default bge-m3 (3-dim vectors) -> must use legacy "knowledge_base" collection
    s_default = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    t_3d = _make_mock_embed_transport(3, calls_3d)
    chroma_1 = chromadb.PersistentClient(path=str(chroma_dir))
    app_1 = create_app(
        settings=s_default,
        chroma_client=chroma_1,
        embed_fn=lambda texts: embed_texts(texts, s_default, transport=t_3d),
    )
    with TestClient(app_1) as client_1:
        ing = client_1.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(doc_a), "visibility": "public"},
        )
        assert ing.status_code == 200
        ov_1 = client_1.get("/api/v1/owner/overview").json()
        assert ov_1["vector_collection"] == "knowledge_base"

    assert "knowledge_base" in [c.name for c in chroma_1.list_collections()]
    calls_after_doc_a = len(calls_3d)
    assert calls_after_doc_a == 1

    # 2. Boot with "BGE-M3:latest" -> still maps to "knowledge_base" with 0 re-embedding on unchanged file
    s_latest = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="BGE-M3:latest",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    app_latest = create_app(
        settings=s_latest,
        chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
        embed_fn=lambda texts: embed_texts(texts, s_latest, transport=t_3d),
    )
    with TestClient(app_latest) as client_latest:
        ov_latest = client_latest.get("/api/v1/owner/overview").json()
        assert ov_latest["vector_collection"] == "knowledge_base"
        re_ing = client_latest.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(doc_a), "visibility": "public"},
        )
        assert re_ing.status_code == 200
        assert re_ing.json()["documents"][0]["skipped"] is True
    assert len(calls_3d) == calls_after_doc_a

    # 3. Boot with new 6-dim embedding model "qwen3-embedding:4b" -> isolated collection, 0 dimension clash
    calls_6d: list[tuple[str, list[str]]] = []
    t_6d = _make_mock_embed_transport(6, calls_6d)
    s_qwen = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="qwen3-embedding:4b",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    chroma_qwen = chromadb.PersistentClient(path=str(chroma_dir))
    app_qwen = create_app(
        settings=s_qwen,
        chroma_client=chroma_qwen,
        embed_fn=lambda texts: embed_texts(texts, s_qwen, transport=t_6d),
    )
    with TestClient(app_qwen) as client_qwen:
        ov_qwen = client_qwen.get("/api/v1/owner/overview").json()
        assert ov_qwen["vector_collection"] == "knowledge_base__qwen3_embedding_4b"
        ing_b = client_qwen.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(doc_b), "visibility": "public"},
        )
        assert ing_b.status_code == 200
        assert ing_b.json()["total_chunks"] >= 1


def _wait_for_vector_sync(client: TestClient, timeout_s: float = 5.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout_s
    last_ov: dict[str, object] = {}
    while time.monotonic() < deadline:
        last_ov = client.get("/api/v1/owner/overview").json()
        if (
            not last_ov.get("vector_sync_in_progress")
            and last_ov.get("chroma_vectors") == last_ov.get("sqlite_chunks")
            and int(last_ov.get("sqlite_chunks", 0)) > 0
        ):
            return last_ov
        time.sleep(0.02)
    return last_ov


def test_auto_sync_missing_vectors_across_dimension_upgrade_preserves_access_policy_and_instant_rollback(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    uploads = data_dir / "knowledge_uploads"
    learned_dir = uploads / "learned"
    alice_sandbox = data_dir / "workspace_sandbox" / "alice"
    learned_dir.mkdir(parents=True)
    alice_sandbox.mkdir(parents=True)

    # English documents queried in Vietnamese (0 lexical overlap -> pure semantic vector proof!)
    priv_doc = uploads / "exec-salary.md"
    priv_doc.write_text(
        "# Compensation\nConfidential executive compensation is 9999.",
        encoding="utf-8",
    )
    restricted_doc = uploads / "git-workflow.md"
    restricted_doc.write_text(
        "# Git Standard\nUse feature/branch-name convention for every PR.",
        encoding="utf-8",
    )
    public_learned = learned_dir / "holiday-policy.md"
    public_learned.write_text(
        "# Holiday Schedule\nCompany annual public holiday schedule.",
        encoding="utf-8",
    )
    temp_orphan_doc = uploads / "obsolete-temp.md"
    temp_orphan_doc.write_text(
        "# Obsolete\nTemporary obsolete note to delete on upgraded model.",
        encoding="utf-8",
    )

    def _mock_chat_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        msgs = body.get("messages", [])
        last_role = msgs[-1].get("role") if msgs else "user"
        if last_role != "tool":
            tcs = [
                {
                    "index": 0,
                    "id": "tc_note",
                    "type": "function",
                    "function": {
                        "name": "write_personal_note",
                        "arguments": json.dumps(
                            {
                                "filename": "alice-diary.md",
                                "content": "# Personal Journal\nAlice personal sandbox journal entry.",
                                "append": False,
                            }
                        ),
                    },
                }
            ]
            return httpx.Response(
                200,
                json={
                    "id": "c_note",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {"role": "assistant", "content": None, "tool_calls": tcs},
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "c_done",
                "object": "chat.completion",
                "created": 1,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Đã lưu ghi chú cá nhân cho bạn."},
                    }
                ],
            },
        )

    oa_client = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_chat_handler)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa_client)

    chroma_dir = tmp_path / "chroma_lifecycle"
    calls_bge_boot1: list[tuple[str, list[str]]] = []
    t_bge_1 = _make_mock_embed_transport(3, calls_bge_boot1)

    # Phase 1: Boot with bge-m3 (3-dim) and index private, restricted, public Learned Knowledge, and Alice Sandbox Note
    s_bge_1 = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="bge-m3",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    app_1 = create_app(
        settings=s_bge_1,
        chat_client=chat_client,
        chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
        embed_fn=lambda texts: embed_texts(texts, s_bge_1, transport=t_bge_1),
    )
    with TestClient(app_1) as c1:
        assert (
            c1.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(priv_doc), "visibility": "private"},
            ).status_code
            == 200
        )
        assert (
            c1.post(
                "/api/v1/knowledge/ingest",
                json={
                    "path": str(restricted_doc),
                    "visibility": "restricted",
                    "allowed_users": ["alice"],
                },
            ).status_code
            == 200
        )
        assert (
            c1.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(public_learned), "visibility": "public"},
            ).status_code
            == 200
        )
        orphan_res = c1.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(temp_orphan_doc), "visibility": "public"},
        )
        assert orphan_res.status_code == 200
        orphan_doc_id = orphan_res.json()["documents"][0]["doc_id"]

        # Create Alice's private Sandbox Note via public HTTP chat endpoint
        note_turn = c1.post(
            "/api/v1/chat",
            headers={"X-Act-As-User": "alice"},
            json={"message": "Hãy ghi chú nhật ký cá nhân vào file alice-diary.md"},
        )
        assert note_turn.status_code == 200

        # Confirm cross-lingual semantic search works on 3-dim bge-m3
        alice_hit_3d = c1.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "alice"},
            json={"query": "quy ước đặt tên nhánh", "top_k": 3},
        )
        assert alice_hit_3d.status_code == 200
        assert any(h["source"] == "git-workflow.md" for h in alice_hit_3d.json()["hits"])

    # Phase 2: Restart on SAME data_dir with 6-dim "qwen3-embedding:4b" WITHOUT calling /reindex!
    calls_qwen_6d: list[tuple[str, list[str]]] = []
    t_qwen_6d = _make_mock_embed_transport(6, calls_qwen_6d)
    s_qwen = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="qwen3-embedding:4b",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    app_2 = create_app(
        settings=s_qwen,
        chat_client=chat_client,
        chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
        embed_fn=lambda texts: embed_texts(texts, s_qwen, transport=t_qwen_6d),
    )
    with TestClient(app_2) as c2:
        ov_2 = _wait_for_vector_sync(c2)
        assert ov_2["vector_collection"] == "knowledge_base__qwen3_embedding_4b"
        assert ov_2["vector_sync_in_progress"] is False
        assert ov_2["sqlite_chunks"] >= 5
        assert ov_2["chroma_vectors"] == ov_2["sqlite_chunks"]

        # Verify 100% Access Policy preservation on 6-dim semantic search (0 shared lexical words!)
        # 1) Owner sees private exec-salary.md; Alice and Bob do NOT
        owner_priv = c2.post(
            "/api/v1/knowledge/search",
            json={"query": "thu nhập mật", "top_k": 3},
        ).json()["hits"]
        assert any(h["source"] == "exec-salary.md" for h in owner_priv)

        alice_priv = c2.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "alice"},
            json={"query": "thu nhập mật", "top_k": 3},
        ).json()["hits"]
        assert all(h["source"] != "exec-salary.md" for h in alice_priv)

        # 2) Alice sees restricted git-workflow.md and her private Sandbox Note alice-diary.md; Bob sees NEITHER
        alice_git = c2.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "alice"},
            json={"query": "quy ước đặt tên nhánh", "top_k": 3},
        ).json()["hits"]
        assert any(h["source"] == "git-workflow.md" for h in alice_git)

        alice_diary = c2.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "alice"},
            json={"query": "nhật ký riêng", "top_k": 3},
        ).json()["hits"]
        assert any("alice-diary.md" in h["source"] for h in alice_diary)

        bob_git = c2.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "bob"},
            json={"query": "quy ước đặt tên nhánh", "top_k": 3},
        ).json()["hits"]
        assert all(h["source"] != "git-workflow.md" for h in bob_git)

        bob_diary = c2.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "bob"},
            json={"query": "nhật ký riêng", "top_k": 3},
        ).json()["hits"]
        assert all("alice-diary.md" not in h["source"] for h in bob_diary)

        # 3) Bob CAN see public Learned Knowledge holiday-policy.md
        bob_pub = c2.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "bob"},
            json={"query": "lịch nghỉ lễ", "top_k": 3},
        ).json()["hits"]
        assert any("holiday-policy.md" in h["source"] for h in bob_pub)

        # Delete temp_orphan_doc while on qwen3-embedding:4b so it becomes an orphan in old "knowledge_base"
        del_res = c2.delete(f"/api/v1/owner/knowledge/documents/{orphan_doc_id}")
        assert del_res.status_code == 200
        expected_remaining_chunks = client_chunks = c2.get("/api/v1/owner/overview").json()["sqlite_chunks"]
        assert client_chunks >= 4

    # Phase 3: Instant rollback to bge-m3 (3-dim) -> 0 chunk re-embedding calls & orphan pruned!
    calls_bge_rollback: list[tuple[str, list[str]]] = []
    t_bge_rollback = _make_mock_embed_transport(3, calls_bge_rollback)
    s_bge_rollback = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="bge-m3",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    app_3 = create_app(
        settings=s_bge_rollback,
        chat_client=chat_client,
        chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
        embed_fn=lambda texts: embed_texts(texts, s_bge_rollback, transport=t_bge_rollback),
    )
    with TestClient(app_3) as c3:
        ov_3 = _wait_for_vector_sync(c3)
        assert ov_3["vector_collection"] == "knowledge_base"
        assert ov_3["chroma_vectors"] == expected_remaining_chunks
        # ZERO embedding calls occurred during startup auto-sync on rollback!
        assert calls_bge_rollback == []

        # Semantic search immediately works on restored 3-dim collection (only 1 embed call for the query itself)
        rollback_search = c3.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "alice"},
            json={"query": "quy ước đặt tên nhánh", "top_k": 3},
        )
        assert rollback_search.status_code == 200
        assert any(h["source"] == "git-workflow.md" for h in rollback_search.json()["hits"])
        assert len(calls_bge_rollback) == 1
        assert calls_bge_rollback[0] == ("bge-m3", ["quy ước đặt tên nhánh"])


def test_non_blocking_startup_fts5_fallback_on_dimension_error_and_auto_recreate_collection(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    uploads = data_dir / "knowledge_uploads"
    uploads.mkdir(parents=True)

    doc_station = uploads / "station-ops.md"
    doc_station.write_text(
        "# Vận hành\nQuy trình vận hành trạm phát sóng nội bộ.",
        encoding="utf-8",
    )
    doc_git = uploads / "git-standard.md"
    doc_git.write_text(
        "# Git Standard\nUse feature/branch-name convention for every PR.",
        encoding="utf-8",
    )

    chroma_dir = tmp_path / "chroma_corrupt"
    # Step 1: Seed SQLite via default bge-m3 (3-dim)
    s_seed = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="bge-m3",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    seed_calls: list[tuple[str, list[str]]] = []
    t_seed = _make_mock_embed_transport(3, seed_calls)
    app_seed = create_app(
        settings=s_seed,
        chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
        embed_fn=lambda texts: embed_texts(texts, s_seed, transport=t_seed),
    )
    with TestClient(app_seed) as c_seed:
        r1 = c_seed.post("/api/v1/knowledge/ingest", json={"path": str(doc_station), "visibility": "public"})
        r2 = c_seed.post("/api/v1/knowledge/ingest", json={"path": str(doc_git), "visibility": "public"})
        assert r1.status_code == 200 and r2.status_code == 200
        first_doc_id = r1.json()["documents"][0]["doc_id"]

    # Simulate a pre-existing corrupted non-default collection holding a stale 3-dim vector for 1 of the 2 docs
    corrupt_client = chromadb.PersistentClient(path=str(chroma_dir))
    corrupt_col = corrupt_client.get_or_create_collection(
        name="knowledge_base__custom_embed_v2",
        embedding_function=None,
        metadata={"hnsw:space": "cosine"},
    )
    corrupt_col.upsert(
        ids=[f"{first_doc_id}:0"],
        embeddings=[[0.9, 0.1, 0.1]],
        documents=["# Vận hành\nQuy trình vận hành trạm phát sóng nội bộ."],
        metadatas=[
            {
                "doc_id": first_doc_id,
                "source": "station-ops.md",
                "section": "vận-hành",
                "owner_id": "owner",
                "visibility": "public",
            }
        ],
    )

    # Gate background batch sync so we can test HTTP responsiveness & FTS5 fallback mid-sync!
    sync_started = threading.Event()
    release_sync = threading.Event()

    class _GatedAsyncEmbedTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            inputs = [str(x) for x in payload["input"]]
            if any("#" in txt for txt in inputs) and not sync_started.is_set():
                sync_started.set()
                await asyncio.to_thread(release_sync.wait, 5.0)
            data = []
            for idx, text in enumerate(inputs):
                low = text.lower()
                vec = [0.01] * 6
                if any(k in low for k in ("nhánh", "branch", "git", "quy ước")):
                    vec[1] = 1.0
                else:
                    vec[2] = 1.0
                data.append({"index": idx, "embedding": vec})
            return httpx.Response(200, json={"data": data})

    s_custom = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="custom-embed:v2",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    t_gated = _GatedAsyncEmbedTransport()
    app_custom = create_app(
        settings=s_custom,
        chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
        embed_fn=lambda texts: embed_texts(texts, s_custom, transport=t_gated),
    )
    with TestClient(app_custom) as c_custom:
        assert sync_started.wait(timeout=3.0)
        # 1. HTTP port is non-blocking and overview reports vector_sync_in_progress=True
        ov_mid = c_custom.get("/api/v1/owner/overview")
        assert ov_mid.status_code == 200
        assert ov_mid.json()["vector_collection"] == "knowledge_base__custom_embed_v2"
        assert ov_mid.json()["vector_sync_in_progress"] is True

        # 2. Query with 1-token FTS overlap ("trạm") out of 5 topic tokens bypasses Fast-Path 1,
        # hits Slot 3b 6-dim query against 3-dim corrupt_col, and MUST gracefully fall back to FTS5!
        fts_fallback = c_custom.post(
            "/api/v1/knowledge/search",
            json={"query": "kiểm tra lịch bảo trì trạm", "top_k": 3},
        )
        assert fts_fallback.status_code == 200
        assert any(h["source"] == "station-ops.md" for h in fts_fallback.json()["hits"])

        # 3. Release background sync -> auto-recreates corrupted non-default collection in 6-dim!
        release_sync.set()
        ov_done = _wait_for_vector_sync(c_custom)
        assert ov_done["vector_sync_in_progress"] is False
        assert ov_done["chroma_vectors"] == ov_done["sqlite_chunks"]

        # 4. Pure semantic 6-dim query now succeeds on the cleanly recreated collection
        sem_ok = c_custom.post(
            "/api/v1/knowledge/search",
            json={"query": "quy ước đặt tên nhánh", "top_k": 3},
        )
        assert sem_ok.status_code == 200
        assert any(h["source"] == "git-standard.md" for h in sem_ok.json()["hits"])


def test_owner_overview_and_ui_expose_vector_sync_status_and_shutdown_cancels_cleanly(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    uploads = data_dir / "knowledge_uploads"
    uploads.mkdir(parents=True)
    doc = uploads / "runbook.md"
    doc.write_text("# Sổ tay\nMã khắc phục sự cố ERR_NET_OFFLINE_42.", encoding="utf-8")
    chroma_dir = tmp_path / "chroma_ui"

    # 1. Seed document on bge-m3
    s_bge = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="bge-m3",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    seed_log: list[tuple[str, list[str]]] = []
    t_seed = _make_mock_embed_transport(3, seed_log)
    with TestClient(
        create_app(
            settings=s_bge,
            chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
            embed_fn=lambda texts: embed_texts(texts, s_bge, transport=t_seed),
        )
    ) as c1:
        assert c1.post("/api/v1/knowledge/ingest", json={"path": str(doc), "visibility": "public"}).status_code == 200

    # 2. Boot on a new model while embedding server hangs -> shutting down app cancels background task cleanly
    entered_slow_embed = threading.Event()
    cancelled_cleanly = threading.Event()

    async def _hanging_embed(_texts: list[str]) -> list[list[float]]:
        entered_slow_embed.set()
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            cancelled_cleanly.set()
            raise
        return []

    s_new = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="nomic-embed-text:v1.5",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    app_hang = create_app(
        settings=s_new,
        chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
        embed_fn=_hanging_embed,
    )
    with TestClient(app_hang) as c_hang:
        assert entered_slow_embed.wait(timeout=3.0)
        ov_hang = c_hang.get("/api/v1/owner/overview").json()
        assert ov_hang["vector_collection"] == "knowledge_base__nomic_embed_text_v1_5"
        assert ov_hang["vector_sync_in_progress"] is True
        assert ov_hang["sqlite_chunks"] >= 1
        assert ov_hang["chroma_vectors"] == 0
    assert cancelled_cleanly.is_set()

    # 3. Boot when embedding server is offline -> FTS5 search still returns 200 & Owner Console UI exposes fields
    def _offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Embedding server offline", request=request)

    t_offline = httpx.MockTransport(_offline_handler)
    app_off = create_app(
        settings=s_new,
        chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
        embed_fn=lambda texts: embed_texts(texts, s_new, transport=t_offline),
    )
    with TestClient(app_off) as c_off:
        fts_res = c_off.post(
            "/api/v1/knowledge/search",
            json={"query": "kiểm tra quy trình khắc phục sự cố ERR_NET_OFFLINE_42", "top_k": 3},
        )
        assert fts_res.status_code == 200
        assert any("ERR_NET_OFFLINE_42" in h["content"] for h in fts_res.json()["hits"])

        ui_js = c_off.get("/ui/app.js")
        assert ui_js.status_code == 200
        js_body = ui_js.text
        assert "vector_collection" in js_body
        assert "sqlite_chunks" in js_body
        assert "vector_sync_in_progress" in js_body


def test_rollback_ingest_skips_unchanged_files_and_reconciles_drifted_chroma_metadata_with_zero_reembeds(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    uploads = data_dir / "knowledge_uploads"
    uploads.mkdir(parents=True)

    doc_stable = uploads / "stable-guide.md"
    doc_stable.write_text("# Git Standard\nUse feature/branch-name for all PRs.", encoding="utf-8")
    doc_policy = uploads / "policy-note.md"
    doc_policy.write_text("# Compensation\nAnnual compensation review guideline 9876.", encoding="utf-8")

    chroma_dir = tmp_path / "chroma_reconcile"

    # Phase 1: Ingest on bge-m3 (doc_stable=public, doc_policy=private)
    calls_bge_1: list[tuple[str, list[str]]] = []
    t_bge_1 = _make_mock_embed_transport(3, calls_bge_1)
    s_bge_1 = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="bge-m3",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    with TestClient(
        create_app(
            settings=s_bge_1,
            chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
            embed_fn=lambda texts: embed_texts(texts, s_bge_1, transport=t_bge_1),
        )
    ) as c1:
        r_s = c1.post("/api/v1/knowledge/ingest", json={"path": str(doc_stable), "visibility": "public"})
        r_p = c1.post("/api/v1/knowledge/ingest", json={"path": str(doc_policy), "visibility": "private"})
        assert r_s.status_code == 200 and r_p.status_code == 200
        policy_doc_id = r_p.json()["documents"][0]["doc_id"]

    # Phase 2: Switch to qwen3-embedding:4b (6-dim), call ingest(force=False) on doc_stable,
    # and mutate doc_policy visibility from private -> public while bge-m3 collection is inactive!
    calls_qwen: list[tuple[str, list[str]]] = []
    t_qwen = _make_mock_embed_transport(6, calls_qwen)
    s_qwen = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="qwen3-embedding:4b",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    with TestClient(
        create_app(
            settings=s_qwen,
            chroma_client=chromadb.PersistentClient(path=str(chroma_dir)),
            embed_fn=lambda texts: embed_texts(texts, s_qwen, transport=t_qwen),
        )
    ) as c2:
        _wait_for_vector_sync(c2)
        ing_qwen = c2.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(doc_stable), "visibility": "public"},
        )
        assert ing_qwen.status_code == 200
        patch_res = c2.patch(
            f"/api/v1/owner/knowledge/documents/{policy_doc_id}",
            json={"visibility": "public", "allowed_users": []},
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["visibility"] == "public"

    # Phase 3: Rollback to bge-m3 -> 0 re-embeds on startup auto-sync, Chroma metadata reconciled to 'public',
    # and POST /api/v1/knowledge/ingest (force=False) on unchanged files performs 0 re-embeds!
    calls_bge_rollback: list[tuple[str, list[str]]] = []
    t_bge_rollback = _make_mock_embed_transport(3, calls_bge_rollback)
    s_bge_2 = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed.local/v1",
        local_embedding_model_id="bge-m3",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    chroma_rollback = chromadb.PersistentClient(path=str(chroma_dir))
    with TestClient(
        create_app(
            settings=s_bge_2,
            chroma_client=chroma_rollback,
            embed_fn=lambda texts: embed_texts(texts, s_bge_2, transport=t_bge_rollback),
        )
    ) as c3:
        _wait_for_vector_sync(c3)
        assert calls_bge_rollback == []

        # (b) Verify Chroma metadata on bge-m3 collection reconciled 'visibility' from 'private' -> 'public'
        bge_col = chroma_rollback.get_collection("knowledge_base")
        stored_metas = bge_col.get(where={"doc_id": policy_doc_id}, include=["metadatas"])["metadatas"]
        assert stored_metas and all(m["visibility"] == "public" for m in stored_metas)

        # (a) Calling POST /api/v1/knowledge/ingest (force=False) on both unchanged files performs 0 re-embeds
        re_s = c3.post("/api/v1/knowledge/ingest", json={"path": str(doc_stable), "visibility": "public"})
        re_p = c3.post("/api/v1/knowledge/ingest", json={"path": str(doc_policy), "visibility": "public"})
        assert re_s.status_code == 200 and re_s.json()["documents"][0]["skipped"] is True
        assert re_p.status_code == 200 and re_p.json()["documents"][0]["skipped"] is True
        assert calls_bge_rollback == []

        # And Bob can immediately discover doc_policy via semantic search on bge-m3
        bob_hits = c3.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "bob"},
            json={"query": "thu nhập", "top_k": 3},
        ).json()["hits"]
        assert any(h["source"] == "policy-note.md" for h in bob_hits)



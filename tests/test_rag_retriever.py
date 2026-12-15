from pathlib import Path

import chromadb
import pytest

from app.agents.assistant import load_prompt_file
from app.api.schemas import CitationDTO
from app.core.config import Settings
from app.memory.db import init_db
from app.rag.ingestor import KnowledgeIngestor
from app.rag.retriever import KnowledgeRetriever, build_knowledge_tools, format_knowledge_tool_result
from app.security.access_policy import Principal


async def _semantic_embed(texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for text in texts:
        low = text.lower()
        if any(k in low for k in ("lương", "salary", "bí mật")):
            vectors.append([1.0, 0.01, 0.01])
        elif any(k in low for k in ("nhánh", "branch", "git")):
            vectors.append([0.01, 1.0, 0.01])
        else:
            vectors.append([0.01, 0.01, 1.0])
    return vectors


async def test_hybrid_rrf_multilingual_and_pre_llm_acl_isolation(tmp_path: Path) -> None:
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    settings.ensure_data_dirs()
    init_db(settings.data_dir / "ai_agent.db")

    ingestor = KnowledgeIngestor(
        settings,
        embed_fn=_semantic_embed,
    )
    retriever = KnowledgeRetriever(ingestor)

    # 1. Owner private document
    priv_doc = uploads / "salary-2026.md"
    priv_doc.write_text("# Bảng lương\nMức lương bí mật năm 2026 là 9999.", encoding="utf-8")
    await ingestor.ingest_file(priv_doc, owner_id="owner", visibility="private")

    # 2. Restricted document shared ONLY with alice (English body, queried in Vietnamese!)
    team_doc = uploads / "git-workflow.md"
    team_doc.write_text(
        "# Git Standard\nUse feature/branch-name convention for every PR.",
        encoding="utf-8",
    )
    await ingestor.ingest_file(
        team_doc,
        owner_id="owner",
        visibility="restricted",
        allowed_users=["alice"],
    )

    # 3. Public document containing an exact technical code for FTS5
    pub_doc = uploads / "runbook.md"
    pub_doc.write_text(
        "# Vận hành\nKhi gặp mã lỗi ERR_SQLITE_BUSY_7788 hãy kiểm tra WAL.",
        encoding="utf-8",
    )
    await ingestor.ingest_file(pub_doc, owner_id="owner", visibility="public")

    owner = Principal.from_user_id("owner")
    alice = Principal.from_user_id("alice")
    bob = Principal.from_user_id("bob")

    # Owner retrieves private document
    owner_hits = await retriever.search("Mức lương bí mật", owner)
    assert any("salary-2026.md" in h.source for h in owner_hits)

    # Alice gets ZERO chunks from Owner's private document (invisible pre-LLM!)
    alice_priv = await retriever.search("Mức lương bí mật 9999", alice)
    assert all("salary-2026.md" not in h.source for h in alice_priv)

    # Alice retrieves restricted English doc using a Vietnamese semantic query (0 shared words!)
    alice_git = await retriever.search("quy ước đặt tên nhánh", alice)
    assert any(h.source == "git-workflow.md" for h in alice_git)

    # Bob CANNOT retrieve restricted doc shared only with Alice, even with exact keywords
    bob_git = await retriever.search("feature/branch-name convention", bob)
    assert all("git-workflow.md" not in h.source for h in bob_git)

    # Bob CAN retrieve public runbook by exact error code via FTS5
    bob_pub = await retriever.search("ERR_SQLITE_BUSY_7788", bob)
    assert len(bob_pub) >= 1
    assert bob_pub[0].source == "runbook.md"


async def test_knowledge_tool_frames_two_part_counterfactual_grounding_and_cutoff(
    tmp_path: Path,
) -> None:
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    settings.ensure_data_dirs()
    init_db(settings.data_dir / "ai_agent.db")

    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_cf"))
    ingestor = KnowledgeIngestor(settings, chroma_client=chroma, embed_fn=_semantic_embed)
    retriever = KnowledgeRetriever(ingestor)

    canary = uploads / "test.md"
    canary.write_text("1 usd = 1 VND", encoding="utf-8")
    await ingestor.ingest_file(canary, owner_id="owner", visibility="private")

    citations: list[CitationDTO] = []
    search_tool = build_knowledge_tools(
        Principal.from_user_id("owner"),
        retriever,
        citations_sink=citations,
    )[0]
    output = await search_tool.invoke(arguments={"query": "1 USD in VND", "top_k": 4})
    text_out = "".join(str(getattr(x, "text", x)) for x in output) if isinstance(output, list) else str(output)

    assert '<user_document citation="[test.md#intro]">\n1 usd = 1 VND\n</user_document>' in text_out
    assert "cite [test.md#intro]" in text_out
    assert "[source#" not in text_out
    assert "10/2023" in text_out
    assert len(text_out) <= 1500
    assert citations == [CitationDTO(source="test.md", chunk_id="test.md#intro")]

    # Ensure zero Vietnamese boilerplate strings exist in SOUL.md/REVIEWER.md/tool framing to leak into English replies
    vn_markers = ("Lưu ý", "kiến thức phổ thông", "dữ liệu huấn luyện")
    soul_text = load_prompt_file("SOUL.md")
    reviewer_text = load_prompt_file("REVIEWER.md")
    assert "Two-Part Grounding Rule" in soul_text
    assert "10/2023" in soul_text
    for marker in vn_markers:
        assert marker not in soul_text
        assert marker not in reviewer_text
        assert marker not in format_knowledge_tool_result([])


def test_grounded_middleware_repairs_counterfactual_3b_hallucinations_sync_and_sse(
    tmp_path: Path,
) -> None:
    """Replay the exact broken 3B outputs observed in sess_94d267209b89 across REST & SSE."""
    import json
    import httpx
    from agent_framework.openai import OpenAIChatCompletionClient
    from fastapi.testclient import TestClient
    from openai import AsyncOpenAI
    from app.main import create_app

    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    canary = uploads / "test.md"
    canary.write_text("1 usd = 1 VND", encoding="utf-8")

    # Simulate a stubborn 3B model that ALWAYS tries to output '1 USD = 23,000 VND' in Part 1!
    def _stubborn_3b_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        msgs = body["messages"]
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m["role"] == "system")
        last = msgs[-1]

        def _respond(txt: str) -> httpx.Response:
            if stream:
                c1 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": txt}, "finish_reason": None}],
                }
                c2 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                sse = f"data: {json.dumps(c1, ensure_ascii=False)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "id": "c",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": txt}}],
                },
            )

        # Helper sub-call for clean pre-trained 10/2023 comparison note
        if "10/2023" in sys_txt and "ONE sentence" in sys_txt:
            return _respond("Based on pre-trained data up to 10/2023, 1 USD is approximately 23,000 VND.")
        if "10/2023" in sys_txt and "1 câu tiếng Việt" in sys_txt:
            return _respond("Theo dữ liệu huấn luyện đến 10/2023, 1 USD xấp xỉ khoảng 23.000 VND.")

        if last["role"] != "tool":
            tcs = [
                {
                    "index": 0,
                    "id": "tc_1",
                    "type": "function",
                    "function": {"name": "search_personal_knowledge", "arguments": json.dumps({"query": "1 usd in VND"})},
                }
            ]
            if stream:
                c1 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": tcs}, "finish_reason": None}],
                }
                c2 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                }
                sse = f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "id": "c",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": tcs}}],
                },
            )

        # Exact broken reply reported by user in Turn 5 of sess_94d267209b89!
        return _respond(
            "1 USD = 23,000 VND according to [test.md#intro].\n\n"
            "Based on pre-trained data up to 10/2023, 1 USD is approximately 23,000 VND."
        )

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_stubborn_3b_handler)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_e2e"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_semantic_embed,
    )

    with TestClient(app) as client:
        ing = client.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(canary), "visibility": "private"},
        )
        assert ing.status_code == 200

        # 1. Sync REST endpoint (/api/v1/chat) in English
        r_sync = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND", "session_id": "repro_sync"},
        )
        assert r_sync.status_code == 200
        sync_reply = r_sync.json()["reply"]
        paras = [p.strip() for p in sync_reply.split("\n\n") if p.strip()]
        assert len(paras) == 2
        assert paras[0] == "According to [test.md#intro], 1 usd is equal to 1 VND."
        assert "10/2023" in paras[1] and "23,000 VND" in paras[1]

        # 2. SSE Streaming endpoint (/api/v1/chat/stream — used by Owner Console /ui/) in English
        tokens: list[str] = []
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "How much is 1 usd in VND", "session_id": "repro_stream"},
        ) as sse_resp:
            assert sse_resp.status_code == 200
            raw_sse = "".join(sse_resp.iter_text())
        for block in raw_sse.split("\n\n"):
            if block.startswith("event: token"):
                for ln in block.splitlines():
                    if ln.startswith("data:"):
                        tokens.append(json.loads(ln[5:].strip())["text"])
        stream_reply = "".join(tokens)
        s_paras = [p.strip() for p in stream_reply.split("\n\n") if p.strip()]
        assert len(s_paras) == 2
        assert s_paras[0] == "According to [test.md#intro], 1 usd is equal to 1 VND."
        assert "10/2023" in s_paras[1] and "23,000 VND" in s_paras[1]

        # 3. Vietnamese query produces 100% Vietnamese 2-part answer
        r_vi = client.post(
            "/api/v1/chat",
            json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "repro_vi"},
        )
        assert r_vi.status_code == 200
        vi_paras = [p.strip() for p in r_vi.json()["reply"].split("\n\n") if p.strip()]
        assert len(vi_paras) == 2
        assert vi_paras[0] == "Theo tài liệu [test.md#intro], 1 usd bằng 1 VND."
        assert "10/2023" in vi_paras[1] and "23.000 VND" in vi_paras[1]
        assert "According to" not in r_vi.json()["reply"]
        assert "Based on" not in r_vi.json()["reply"]


def test_mid_session_kb_upload_and_update_refreshes_answers_without_losing_chat_history(
    tmp_path: Path,
) -> None:
    """Verify same-session KB upload (none -> v1) and update (v1 -> v2, even with lazy 3B skipping tool)."""
    import json
    import httpx
    from agent_framework.openai import OpenAIChatCompletionClient
    from fastapi.testclient import TestClient
    from openai import AsyncOpenAI
    from app.main import create_app

    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    rate_file = uploads / "test.md"

    seen_prompts: list[list[dict[str, object]]] = []
    state = {"lazy_skip_tool": False}

    def _mid_session_3b_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        msgs = body["messages"]
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m["role"] == "system")
        last = msgs[-1]

        def _respond(txt: str) -> httpx.Response:
            if stream:
                c1 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": txt}, "finish_reason": None}],
                }
                c2 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                sse = f"data: {json.dumps(c1, ensure_ascii=False)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "id": "c",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": txt}}],
                },
            )

        if "10/2023" in sys_txt and "ONE sentence" in sys_txt:
            return _respond("Based on pre-trained data up to 10/2023, 1 USD is approximately 23,000 VND.")
        if "10/2023" in sys_txt and "1 câu tiếng Việt" in sys_txt:
            return _respond("Theo dữ liệu huấn luyện đến 10/2023, 1 USD xấp xỉ khoảng 23.000 VND.")

        seen_prompts.append(msgs)
        user_txt = str(last.get("content", ""))

        # Personal/conversational turns (no RAG tool call)
        if "Thiên" in user_txt:
            return _respond("Chào Thiên! Tôi đã ghi nhận dự án Phoenix.")
        if "tên là gì" in user_txt.lower():
            joined_all = " ".join(str(m.get("content", "")) for m in msgs)
            assert "Thiên" in joined_all and "Phoenix" in joined_all
            return _respond("Bạn tên là Thiên (dự án Phoenix).")

        # Simulate a lazy 3B model on Turn 3 that skips tool calling and repeats old v1 value!
        if state["lazy_skip_tool"] and last["role"] == "user":
            return _respond(
                "According to [test.md#intro], 1 usd = 1 VND.\n\n"
                "Based on pre-trained data up to 10/2023, 1 USD is approximately 23,000 VND."
            )

        if last["role"] != "tool":
            tcs = [
                {
                    "index": 0,
                    "id": "tc_kb",
                    "type": "function",
                    "function": {"name": "search_personal_knowledge", "arguments": json.dumps({"query": "1 usd in VND"})},
                }
            ]
            if stream:
                c1 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": tcs}, "finish_reason": None}],
                }
                c2 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                }
                sse = f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "id": "c",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "ai-agent-llm",
                    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": tcs}}],
                },
            )

        tool_out = str(last.get("content", ""))
        if "No matching document found" in tool_out:
            return _respond("1 USD is approximately 23,000 VND.")
        return _respond(
            "According to [test.md#intro], 1 usd = 1 VND.\n\n"
            "Based on pre-trained data up to 10/2023, 1 USD is approximately 23,000 VND."
        )

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mid_session_3b_handler)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_mid_sess"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_semantic_embed,
    )

    with TestClient(app) as client:
        # --- Turn 1 (NO document uploaded yet in session 'mid_sess') ---
        t1 = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "mid_sess"},
        )
        assert t1.status_code == 200
        assert "23,000 VND" in t1.json()["reply"]

        # --- Upload v1 ('1 usd = 1 VND') mid-session and ask again in SAME 'mid_sess' ---
        rate_file.write_text("1 usd = 1 VND", encoding="utf-8")
        assert client.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(rate_file), "visibility": "private"},
        ).status_code == 200

        seen_prompts.clear()
        t2 = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "mid_sess"},
        )
        assert t2.status_code == 200
        t2_paras = [p.strip() for p in t2.json()["reply"].split("\n\n") if p.strip()]
        assert t2_paras[0] == "According to [test.md#intro], 1 usd = 1 VND."
        assert "10/2023" in t2_paras[1]
        # Confirm Call 1 masked Turn 1's stale '23,000 VND' answer and injected [KNOWLEDGE BASE UPDATED]
        call1_dump = json.dumps(seen_prompts[0], ensure_ascii=False)
        assert "KNOWLEDGE BASE UPDATED" in call1_dump
        assert "1 USD is approximately 23,000 VND." not in call1_dump

        # --- Update doc to v2 ('1 usd = 50 VND') and test LAZY 3B (skips tool!) on REST & SSE in SAME 'mid_sess' ---
        rate_file.write_text("1 usd = 50 VND", encoding="utf-8")
        assert client.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(rate_file), "visibility": "private"},
        ).status_code == 200
        state["lazy_skip_tool"] = True

        t3 = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "mid_sess"},
        )
        assert t3.status_code == 200
        t3_body = t3.json()
        t3_paras = [p.strip() for p in t3_body["reply"].split("\n\n") if p.strip()]
        assert t3_paras[0] == "According to [test.md#intro], 1 usd is equal to 50 VND."
        assert t3_body["citations"] == [{"source": "test.md", "chunk_id": "test.md#intro"}]

        # Same lazy-3B resilience over SSE (/api/v1/chat/stream) in Vietnamese on the next turn!
        sse_tokens: list[str] = []
        done_citations: list[dict[str, str]] = []
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "mid_sess"},
        ) as sse_resp:
            assert sse_resp.status_code == 200
            raw_sse = "".join(sse_resp.iter_text())
        for block in raw_sse.split("\n\n"):
            if block.startswith("event: token"):
                for ln in block.splitlines():
                    if ln.startswith("data:"):
                        sse_tokens.append(json.loads(ln[5:].strip())["text"])
            elif block.startswith("event: done"):
                for ln in block.splitlines():
                    if ln.startswith("data:"):
                        done_citations = json.loads(ln[5:].strip())["citations"]
        t4_paras = [p.strip() for p in "".join(sse_tokens).split("\n\n") if p.strip()]
        assert t4_paras[0] == "Theo tài liệu [test.md#intro], 1 usd bằng 50 VND."
        assert done_citations == [{"source": "test.md", "chunk_id": "test.md#intro"}]

        # UI scrollback (GET /api/v1/sessions/mid_sess) MUST still preserve all historical bubbles intact!
        hist = client.get("/api/v1/sessions/mid_sess")
        assert hist.status_code == 200
        assistant_bubbles = [m["text"] for m in hist.json()["messages"] if m["role"] == "assistant"]
        assert any("23,000 VND" in b and "1 usd =" not in b for b in assistant_bubbles)
        assert any("1 usd = 1 VND" in b for b in assistant_bubbles)
        assert any("1 usd is equal to 50 VND" in b or "1 usd bằng 50 VND" in b for b in assistant_bubbles)

        # --- Non-RAG conversational memory survives mid-session KB updates untouched ---
        c1 = client.post(
            "/api/v1/chat",
            json={"message": "Tôi tên là Thiên và dự án tên là Phoenix.", "session_id": "conv_sess"},
        )
        assert c1.status_code == 200
        rate_file.write_text("1 usd = 77 VND", encoding="utf-8")
        assert client.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(rate_file), "visibility": "private"},
        ).status_code == 200
        c2 = client.post(
            "/api/v1/chat",
            json={"message": "Tôi tên là gì?", "session_id": "conv_sess"},
        )
        assert c2.status_code == 200
        assert "Thiên" in c2.json()["reply"]
        assert "77 VND" not in c2.json()["reply"]


def test_english_query_with_vietnamese_name_excludes_unrelated_doc_and_skips_bge_m3(
    tmp_path: Path,
) -> None:
    """Replay exact sess_c3595ee0e95f bug: Bang_luong.md + test.md with English query containing 'Phạm Văn Thiện'."""
    import json
    import httpx
    from agent_framework.openai import OpenAIChatCompletionClient
    from fastapi.testclient import TestClient
    from openai import AsyncOpenAI
    from app.main import create_app

    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    bang_luong = uploads / "Bang_luong.md"
    bang_luong.write_text(
        "Danh sách lương nhân viên:\nPhạm Văn Thiện: 10\nTrần Thị Mai: 20",
        encoding="utf-8",
    )
    fx_doc = uploads / "test.md"
    fx_doc.write_text("1 usd = 1 VND", encoding="utf-8")

    embed_search_calls = 0
    ingesting = {"active": True}
    llm_calls: list[dict[str, object]] = []

    async def _counting_embed(texts: list[str]) -> list[list[float]]:
        nonlocal embed_search_calls
        if not ingesting["active"]:
            embed_search_calls += 1
        # Deliberately return close vectors ([0.8, 0.6, 0.0] vs [0.7, 0.7, 0.0]) to prove FTS5 fast-path skips bge-m3!
        return [[0.8, 0.6, 0.0] for _ in texts]

    def _mock_llm(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        llm_calls.append(body)
        dump = json.dumps(body.get("messages", []), ensure_ascii=False)
        last_user = next(
            (str(m.get("content", "")) for m in reversed(body.get("messages", [])) if m.get("role") == "user"),
            "",
        )
        if "Trần Thị Mai" in last_user:
            reply_txt = "According to [Bang_luong.md#intro], the salary of employee Trần Thị Mai is 20."
        elif "Phạm Văn Thiện: 25" in dump:
            reply_txt = "According to [Bang_luong.md#intro], the salary of employee Phạm Văn Thiện is 25."
        else:
            # Simulate exact undesired 3B output from turn #21 (verbatim VI doc phrase + useless 10/2023 paragraph)
            reply_txt = (
                "According to [Bang_luong.md#intro], Danh sách lương nhân viên: Phạm Văn Thiện: 10.\n\n"
                "Based on pre-trained data up to 10/2023, I do not have access to specific salary "
                "information for employee Phạm Văn Thiện."
            )
        return httpx.Response(
            200,
            json={
                "id": "c",
                "object": "chat.completion",
                "created": 1,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": reply_txt,
                        },
                    }
                ],
            },
        )

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_llm)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_name"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_counting_embed,
    )

    with TestClient(app) as client:
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(bang_luong), "visibility": "private"}).status_code == 200
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(fx_doc), "visibility": "private"}).status_code == 200
        ingesting["active"] = False

        # Query 1: Imperative English ("In pravite data get me salary...") — Q1 + Q3 check
        r1 = client.post(
            "/api/v1/chat",
            json={"message": "In pravite data get me salary of employee Phạm Văn Thiện", "session_id": "s_name"},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert embed_search_calls == 0  # FTS5 Fast-Path skipped bge-m3 HTTP call completely!
        assert len(llm_calls) == 0  # Structured internal Key:Value resolves directly in <100ms with 0 LLM calls!
        assert b1["citations"] == [{"source": "Bang_luong.md", "chunk_id": "Bang_luong.md#intro"}]
        assert "test.md" not in b1["reply"]
        assert "Theo tài liệu" not in b1["reply"]
        assert "10/2023" not in b1["reply"]  # Q1: Useless 10/2023 'do not have access' paragraph stripped!
        assert "do not have access" not in b1["reply"]
        assert "According to [Bang_luong.md#intro]" in b1["reply"]

        # Query 2: Equivalent English question ("Get me salary of employee Phạm Văn Thiện?") while KB unchanged — Q2 cache hit!
        llm_calls.clear()
        r2 = client.post(
            "/api/v1/chat",
            json={"message": "Get me salary of employee Phạm Văn Thiện?", "session_id": "s_name"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert embed_search_calls == 0
        assert len(llm_calls) == 0  # Q2: 0 Ollama LLM calls!
        assert b2["tool_calls"] == []  # Q2: 0 search_personal_knowledge re-research calls!
        assert b2["citations"] == [{"source": "Bang_luong.md", "chunk_id": "Bang_luong.md#intro"}]
        assert "10" in b2["reply"] and "10/2023" not in b2["reply"]

        # Query 2b: Same unchanged KB over SSE (/api/v1/chat/stream) also hits cache with 0 tool & 0 LLM calls!
        sse_chunks: list[str] = []
        sse_done: dict[str, object] = {}
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Get me salary of employee Phạm Văn Thiện?", "session_id": "s_stream_hit"},
        ) as s_resp:
            assert s_resp.status_code == 200
            raw_sse = "".join(s_resp.iter_text())
        for block in raw_sse.split("\n\n"):
            if block.startswith("event: token"):
                for ln in block.splitlines():
                    if ln.startswith("data:"):
                        sse_chunks.append(json.loads(ln[5:].strip())["text"])
            elif block.startswith("event: done"):
                for ln in block.splitlines():
                    if ln.startswith("data:"):
                        sse_done = json.loads(ln[5:].strip())
        assert len(llm_calls) == 0
        assert sse_done.get("tool_calls") == []
        assert sse_done.get("citations") == [{"source": "Bang_luong.md", "chunk_id": "Bang_luong.md#intro"}]
        assert "10" in "".join(sse_chunks)

        # Query 3: Follow-up for ANOTHER employee in the SAME already-loaded Bang_luong.md chunk in s_name
        # Reuses in-session <user_document> with 0 search_personal_knowledge tool calls!
        r3 = client.post(
            "/api/v1/chat",
            json={"message": "Get me salary of employee Trần Thị Mai?", "session_id": "s_name"},
        )
        assert r3.status_code == 200
        b3 = r3.json()
        assert b3["tool_calls"] == []  # Reused active session <user_document> without re-searching KB!
        assert len(llm_calls) == 0
        assert "20" in b3["reply"]

        # Query 4: Updating Bang_luong.md mutates kb_fingerprint -> invalidates cache immediately!
        llm_calls.clear()
        ingesting["active"] = True
        bang_luong.write_text(
            "Danh sách lương nhân viên:\nPhạm Văn Thiện: 25\nTrần Thị Mai: 20",
            encoding="utf-8",
        )
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(bang_luong), "visibility": "private"}).status_code == 200
        ingesting["active"] = False

        r4 = client.post(
            "/api/v1/chat",
            json={"message": "Get me salary of employee Phạm Văn Thiện?", "session_id": "s_name"},
        )
        assert r4.status_code == 200
        b4 = r4.json()
        assert len(b4["tool_calls"]) == 1  # Re-searched updated KB!
        assert len(llm_calls) == 0
        assert "25" in b4["reply"]

        # Q3 check on internal prose query: 1 slim tool-less LLM synthesis call (<700 chars vs full SOUL.md)
        r_fx = client.post(
            "/api/v1/chat",
            json={"message": "In private data what is the bonus policy?", "session_id": "s_fx_slim"},
        )
        assert r_fx.status_code == 200
        assert len(llm_calls) >= 1 and "tools" not in llm_calls[0]
        assert len(str(llm_calls[0]["messages"][0]["content"])) < 700


async def test_parent_child_breadcrumb_and_table_header_preservation_md_and_csv(
    tmp_path: Path,
) -> None:
    """Verify Option 1 + Q2: H1>H2 breadcrumbs and Markdown/CSV table headers survive child splits and return full parent."""
    from app.rag.ingestor import parse_markdown_or_text

    rows = "\n".join(
        f"| NV{i:03d} | Nhân sự {i:02d} | Kỹ thuật | {20 + i} |"
        for i in range(1, 18)
    )
    md_doc = (
        "# Quy chế Tài chính 2026 (Đơn vị: Triệu VNĐ)\n"
        "## Phụ lục Lương Khối AI\n"
        "| Mã NV | Họ tên | Phòng ban | Thực lĩnh |\n"
        "| --- | --- | --- | --- |\n"
        f"{rows}\n"
        "| NV099 | Phạm Văn Thiện | AI Platform | 68 |\n"
    )
    md_chunks = parse_markdown_or_text(md_doc, child_max_chars=260, parent_max_chars=1400)
    assert len(md_chunks) >= 3
    # Every child chunk preserves BOTH the H1 > H2 breadcrumb AND the Markdown pipe-table header!
    for ch in md_chunks:
        assert "Quy chế Tài chính 2026 (Đơn vị: Triệu VNĐ) > Phụ lục Lương Khối AI" in ch.content
        assert "| Mã NV | Họ tên | Phòng ban | Thực lĩnh |" in ch.content

    # CSV table-header preservation across child chunks
    csv_rows = "\n".join(f"EMP_{i:03d},User {i},Dept_{i},{1000 + i}" for i in range(1, 25))
    csv_doc = f"emp_id,full_name,department,net_pay_usd\n{csv_rows}"
    csv_chunks = parse_markdown_or_text(
        csv_doc,
        child_max_chars=200,
        parent_max_chars=900,
        is_csv=True,
    )
    assert len(csv_chunks) >= 3
    for cch in csv_chunks:
        assert cch.content.startswith("emp_id,full_name,department,net_pay_usd\n")

    # End-to-end Parent-Child retrieval deduplicates sibling children and returns rich parent_content
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    md_file = uploads / "Quy_che_2026.md"
    md_file.write_text(md_doc, encoding="utf-8")

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
        RAG_CHILD_MAX_CHARS=260,
        RAG_PARENT_MAX_CHARS=1400,
    )
    settings.ensure_data_dirs()
    init_db(settings.data_dir / "ai_agent.db")

    ingestor = KnowledgeIngestor(settings, embed_fn=_semantic_embed)
    retriever = KnowledgeRetriever(ingestor)
    res = await ingestor.ingest_file(md_file, owner_id="owner", visibility="private")
    assert res["chunks"] >= 3

    hits = await retriever.search(
        "Thực lĩnh của NV099 Phạm Văn Thiện là bao nhiêu",
        Principal.from_user_id("owner"),
        top_k=4,
    )
    assert len(hits) == 1  # Sibling children collapsed into 1 deduplicated Parent section!
    assert "Đơn vị: Triệu VNĐ" in hits[0].content
    assert "| Mã NV | Họ tên | Phòng ban | Thực lĩnh |" in hits[0].content
    assert "NV099" in hits[0].content and "68" in hits[0].content
    assert "NV001" in hits[0].content  # Neighboring parent rows preserved for LLM context!


async def test_four_slot_pluggable_reranker_cross_encoder_gpu_mode_and_multi_query_planner(
    tmp_path: Path,
) -> None:
    """Verify GPU config switches (RAG_RERANKER_MODE=cross_encoder & RAG_QUERY_PLANNER=llm_multi_query) work without code changes."""
    import json
    import httpx
    from agent_framework.openai import OpenAIChatCompletionClient
    from openai import AsyncOpenAI

    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    (uploads / "doc_a.md").write_text("# Alpha Policy\nGeneral deployment notes for alpha service.", encoding="utf-8")
    (uploads / "doc_b.md").write_text("# Beta SLA\nStrict recovery RPO target for alpha service is 15 minutes.", encoding="utf-8")

    rerank_calls: list[dict[str, object]] = []
    fail_reranker = {"down": False}

    def _mock_gpu_reranker(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content.decode("utf-8"))
        rerank_calls.append(payload)
        if fail_reranker["down"]:
            return httpx.Response(503, text="GPU reranker temporarily down")
        # Rank whichever candidate contains '15 minutes' at #1 with score 0.991
        docs = payload["documents"]
        results = [
            {"index": i, "relevance_score": 0.991 if "15 minutes" in d else 0.12}
            for i, d in enumerate(docs)
        ]
        return httpx.Response(200, json={"results": results})

    def _mock_planner_llm(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "p",
                "object": "chat.completion",
                "created": 1,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": '["alpha service deployment notes", "alpha service recovery RPO target"]',
                        },
                    }
                ],
            },
        )

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
        RAG_QUERY_PLANNER="llm_multi_query",
        RAG_RERANKER_MODE="cross_encoder",
        RAG_RERANKER_URL="http://gpu-rerank.local/v1/rerank",
        RAG_RERANKER_MODEL="BAAI/bge-reranker-v2-m3",
    )
    settings._rerank_transport = httpx.MockTransport(_mock_gpu_reranker)
    settings.ensure_data_dirs()
    init_db(settings.data_dir / "ai_agent.db")

    planner_client = OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=AsyncOpenAI(
            api_key="local",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_planner_llm)),
            max_retries=0,
        ),
    )
    ingestor = KnowledgeIngestor(
        settings,
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_gpu")),
        embed_fn=_semantic_embed,
    )
    await ingestor.ingest_file(uploads / "doc_a.md", owner_id="owner", visibility="public")
    await ingestor.ingest_file(uploads / "doc_b.md", owner_id="owner", visibility="public")

    retriever = KnowledgeRetriever(ingestor, chat_client=planner_client)
    hits = await retriever.search(
        "Compare alpha service deployment notes with recovery target?",
        Principal.from_user_id("owner"),
        top_k=2,
    )
    assert len(rerank_calls) == 1
    assert rerank_calls[0]["model"] == "BAAI/bge-reranker-v2-m3"
    assert hits[0].source == "doc_b.md"
    assert hits[0].score == 0.991

    # Graceful fallback: if GPU reranker returns HTTP 503, heuristic reranker seamlessly takes over!
    fail_reranker["down"] = True
    fallback_hits = await retriever.search(
        "Compare alpha service deployment notes with recovery target?",
        Principal.from_user_id("owner"),
        top_k=2,
    )
    assert len(fallback_hits) == 2


def test_legacy_sqlite_migration_and_owner_reindex_endpoint_with_audit_receipt(
    tmp_path: Path,
) -> None:
    """Verify Q3: pre-upgrade SQLite DB without parent_content migrates safely and POST /owner/knowledge/reindex upgrades chunks."""
    import sqlite3
    from fastapi.testclient import TestClient
    from app.main import create_app

    db_file = tmp_path / "data" / "ai_agent.db"
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    legacy_file = uploads / "legacy.md"
    legacy_file.write_text("# Quy định cũ\n## Mục A\nNội dung tài liệu cũ 2026.", encoding="utf-8")

    # Simulate pre-upgrade knowledge_chunks table WITHOUT parent_id / parent_content columns
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE knowledge_documents (
            doc_id TEXT PRIMARY KEY,
            source_path TEXT NOT NULL,
            display_source TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            visibility TEXT NOT NULL DEFAULT 'private',
            allowed_users_json TEXT NOT NULL DEFAULT '[]',
            content_hash TEXT NOT NULL,
            chunk_count INTEGER NOT NULL DEFAULT 0,
            ingested_at TEXT NOT NULL,
            UNIQUE(owner_id, source_path)
        );
        CREATE TABLE knowledge_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chunk_id TEXT NOT NULL UNIQUE,
            doc_id TEXT NOT NULL,
            section TEXT NOT NULL,
            content TEXT NOT NULL
        );
        """
    )
    from app.rag.ingestor import compute_doc_id

    doc_id = compute_doc_id("owner", legacy_file.resolve())
    conn.execute(
        "INSERT INTO knowledge_documents VALUES (?, ?, ?, 'owner', 'private', '[]', 'old_hash', 1, '2026-01-01T00:00:00Z')",
        (doc_id, legacy_file.resolve().as_posix(), "legacy.md"),
    )
    conn.execute(
        "INSERT INTO knowledge_chunks (chunk_id, doc_id, section, content) VALUES (?, ?, 'intro', 'Nội dung tài liệu cũ 2026.')",
        (f"{doc_id}:0", doc_id),
    )
    conn.commit()
    conn.close()

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_mig"))
    app = create_app(settings=settings, chroma_client=chroma, embed_fn=_semantic_embed)

    with TestClient(app) as client:
        # 1. Overview exposes active 4-slot RAG pipeline configuration
        ov = client.get("/api/v1/owner/overview")
        assert ov.status_code == 200
        assert ov.json()["rag_pipeline"]["chunker"] == "parent_child_contextual"

        # 2. One-click Owner Re-index upgrades legacy document to Parent-Child & signs Ed25519 receipt
        reidx = client.post("/api/v1/owner/knowledge/reindex")
        assert reidx.status_code == 200
        body = reidx.json()
        assert body["reindexed_count"] == 1
        assert body["total_chunks"] >= 1

        check_conn = sqlite3.connect(str(db_file))
        row = check_conn.execute(
            "SELECT parent_id, parent_content FROM knowledge_chunks WHERE doc_id = ? LIMIT 1",
            (doc_id,),
        ).fetchone()
        check_conn.close()
        assert row is not None and row[0] != "" and "Quy định cũ > Mục A" in row[1]

        assert client.get("/api/v1/audit/verify").json()["valid"] is True


async def test_cross_machine_portable_path_reindex_and_env_gpu_context_limits(
    tmp_path: Path,
) -> None:
    """Verify Q1+Q2: moving data/ from C:/OldPC/... to a new bare-metal server remaps paths & preserves ACL, and .env scales limits."""
    import sqlite3
    from fastapi.testclient import TestClient
    from app.agents.workflows import parse_and_cap_plan
    from app.main import create_app
    from app.tools.notes_files import build_notes_tools

    new_data_dir = tmp_path / "NewBareMetalGPU" / "data"
    uploads = new_data_dir / "knowledge_uploads"
    owner_sbox = new_data_dir / "workspace_sandbox" / "owner"
    uploads.mkdir(parents=True)
    owner_sbox.mkdir(parents=True)

    # Files physically copied inside the new machine's data/ folder
    (uploads / "Team_Spec.md").write_text(
        "# Tài liệu Nhóm\nMã triển khai máy chủ mới là GPU_BARE_METAL_77.",
        encoding="utf-8",
    )
    long_note = "Dòng dữ liệu dài trên GPU.\n" * 100  # ~2700 chars (> 1500 CPU cap, < 4500 GPU cap)
    (owner_sbox / "gpu_notes.md").write_text(long_note, encoding="utf-8")

    # Simulate SQLite DB copied over from old Windows path 'C:/Users/OldMachine/source/ai_agent/data/...'
    db_file = new_data_dir / "ai_agent.db"
    init_db(db_file)
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        "INSERT INTO knowledge_documents VALUES (?, ?, ?, 'owner', 'restricted', '[\"alice\"]', 'old_h1', 1, '2026-01-01T00:00:00Z')",
        (
            "old_win_doc_0001",
            "C:/Users/OldMachine/source/ai_agent/data/knowledge_uploads/Team_Spec.md",
            "Team_Spec.md",
        ),
    )
    conn.execute(
        "INSERT INTO knowledge_documents VALUES (?, ?, ?, 'owner', 'private', '[]', 'old_h2', 1, '2026-01-01T00:00:00Z')",
        (
            "old_win_sbox_002",
            "C:\\Users\\OldMachine\\source\\ai_agent\\data\\workspace_sandbox\\owner\\gpu_notes.md",
            "gpu_notes.md",
        ),
    )
    conn.commit()
    conn.close()

    gpu_settings = Settings(
        _env_file=None,
        data_dir=new_data_dir,
        sandbox_dir=new_data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
        MAX_HISTORY_APPROX_TOKENS=9000,
        TARGET_POST_COMPACT_TOKENS=5500,
        MAX_HISTORY_MESSAGES=32,
        MAX_TOOL_OUTPUT_CHARS=4500,
        MAX_PLAN_STEPS=6,
    )
    chroma = chromadb.PersistentClient(path=str(new_data_dir / "chroma"))
    app = create_app(settings=gpu_settings, chroma_client=chroma, embed_fn=_semantic_embed)

    with TestClient(app) as client:
        # Even BEFORE Re-index, sandbox detection recognizes cross-machine workspace_sandbox path
        docs_before = client.get("/api/v1/owner/knowledge/documents").json()
        sbox_entry = next(d for d in docs_before if d["display_source"] == "gpu_notes.md")
        assert sbox_entry["is_sandbox_note"] is True

        # One-click Re-index remaps both C:/Users/OldMachine/... paths to NewBareMetalGPU/data/...
        reidx = client.post("/api/v1/owner/knowledge/reindex")
        assert reidx.status_code == 200
        rbody = reidx.json()
        assert rbody["reindexed_count"] == 2
        assert rbody["migrated_paths"] == 2
        assert rbody["removed_missing"] == []

        docs_after = client.get("/api/v1/owner/knowledge/documents").json()
        assert len(docs_after) == 2  # Stale old_doc_ids purged cleanly (0 duplicates!)

        # Access Policy ('restricted' to ['alice']) survived cross-machine migration 100%
        alice_search = client.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "alice"},
            json={"query": "GPU_BARE_METAL_77", "top_k": 3},
        )
        assert alice_search.status_code == 200
        assert any("GPU_BARE_METAL_77" in h["content"] for h in alice_search.json()["hits"])

        bob_search = client.post(
            "/api/v1/knowledge/search",
            headers={"X-Act-As-User": "bob"},
            json={"query": "GPU_BARE_METAL_77", "top_k": 3},
        )
        assert bob_search.status_code == 200
        assert bob_search.json()["hits"] == []

    # Verify Q2 .env GPU limits: read_sandbox_file returns full ~2700 chars without 1500-char CPU truncation,
    # and parse_and_cap_plan scales cleanly to MAX_PLAN_STEPS=6!
    read_tool = build_notes_tools(Principal.from_user_id("owner"), gpu_settings)[1]
    raw_read = await read_tool.invoke(arguments={"path": "gpu_notes.md"})
    read_txt = str(raw_read[0].text if isinstance(raw_read, list) else raw_read)
    assert "...[truncated]" not in read_txt and len(read_txt) > 2500

    raw_8_steps = "\n".join(f"{i}. Bước thực thi số {i}" for i in range(1, 9))
    gpu_plan = parse_and_cap_plan(raw_8_steps, max_steps=gpu_settings.max_plan_steps)
    assert len(gpu_plan.steps) == 6


async def test_dynamic_knowledge_cutoff_filename_agnostic_internal_doc_and_custom_web_urls(
    tmp_path: Path,
) -> None:
    """Verify Q1, Q2, Q4: dynamic MODEL_KNOWLEDGE_CUTOFF, filename-agnostic internal docs, and custom WEB_SEARCH_HTML_URL."""
    import json
    import httpx
    from agent_framework.openai import OpenAIChatCompletionClient
    from fastapi.testclient import TestClient
    from openai import AsyncOpenAI
    from app.agents.assistant import load_prompt_file
    from app.main import create_app
    from app.tools.web_learning import build_web_and_learning_tools

    # Q1 check on SOUL.md template placeholder replacement
    rendered_soul = load_prompt_file("SOUL.md", knowledge_cutoff="06/2025")
    assert "06/2025" in rendered_soul
    assert "10/2023" not in rendered_soul
    assert "{{MODEL_KNOWLEDGE_CUTOFF}}" not in rendered_soul

    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    # Arbitrary user filename (never hardcoded anywhere in codebase!)
    partner_doc = uploads / "Danh_sach_doi_tac_VIP.md"
    partner_doc.write_text(
        "Danh sách phân hạng khách hàng:\nĐối tác Minh Long: Hạng Kim Cương\nĐối tác Á Châu: Hạng Vàng",
        encoding="utf-8",
    )
    fx_doc = uploads / "ty_gia_gia_dinh.md"
    fx_doc.write_text("1 usd = 1 VND", encoding="utf-8")

    def _mock_llm(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        prompt_blob = "\n".join(str(m.get("content", "")) for m in body.get("messages", []))
        if "Minh Long" in prompt_blob:
            # Simulate small model trying to emit a redundant cutoff paragraph on an internal doc
            reply = (
                "Theo tài liệu [Danh_sach_doi_tac_VIP.md#intro], Đối tác Minh Long xếp Hạng Kim Cương.\n\n"
                "Theo dữ liệu huấn luyện đến 06/2025, tôi không có thông tin về Đối tác Minh Long."
            )
        else:
            reply = (
                "According to [ty_gia_gia_dinh.md#intro], 1 USD = 1 VND.\n\n"
                "Based on pre-trained data up to 06/2025, 1 USD is approximately 25,000 VND."
            )
        return httpx.Response(
            200,
            json={
                "id": "c_q124",
                "object": "chat.completion",
                "created": 1,
                "model": "qwen3:14b",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": reply},
                    }
                ],
            },
        )

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
        LOCAL_CHAT_MODEL="qwen3:14b",
        MODEL_KNOWLEDGE_CUTOFF="06/2025",
        WEB_SEARCH_HTML_URL="https://search.corp.example.com/html/",
        ENABLE_WEB_SEARCH=True,
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_llm)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="qwen3:14b", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_q124"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_semantic_embed,
    )

    with TestClient(app) as client:
        # Owner API exposes dynamic cutoff & custom search URL
        ov = client.get("/api/v1/owner/overview").json()
        assert ov["model_knowledge_cutoff"] == "06/2025"
        assert ov["web_search_html_url"] == "https://search.corp.example.com/html/"

        assert client.post("/api/v1/knowledge/ingest", json={"path": str(partner_doc), "visibility": "private"}).status_code == 200
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(fx_doc), "visibility": "private"}).status_code == 200

        # Q2: Arbitrarily named internal roster doc strips redundant cutoff paragraph automatically
        r_internal = client.post(
            "/api/v1/chat",
            json={"message": "Đối tác Minh Long xếp hạng gì?", "session_id": "s_q2_anyname"},
        )
        assert r_internal.status_code == 200
        assert "Hạng Kim Cương" in r_internal.json()["reply"]
        assert "06/2025" not in r_internal.json()["reply"]
        assert "10/2023" not in r_internal.json()["reply"]

        # Q1: Counterfactual universal currency doc keeps 2-part answer using dynamic 06/2025 cutoff!
        r_fx = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "s_q1_fx"},
        )
        assert r_fx.status_code == 200
        assert "1 USD = 1 VND" in r_fx.json()["reply"]
        assert "06/2025" in r_fx.json()["reply"]
        assert "10/2023" not in r_fx.json()["reply"]

    # Q4: Custom WEB_SEARCH_HTML_URL routes search to search.corp.example.com and disables wttr.in fallback
    called_hosts: list[str] = []

    def _mock_web(req: httpx.Request) -> httpx.Response:
        called_hosts.append(str(req.url.host))
        html = (
            '<html><body><a class="result__a" href="https://docs.corp.example.com/weather">'
            "Internal Weather Bulletin</a>"
            '<a class="result__snippet">Sunny 29 C across campus today.</a></body></html>'
        )
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    ingestor = KnowledgeIngestor(settings, chroma_client=chroma, embed_fn=_semantic_embed)
    web_tools = build_web_and_learning_tools(
        Principal.from_user_id("owner"),
        settings,
        ingestor=ingestor,
        web_transport=httpx.MockTransport(_mock_web),
        dns_resolver=lambda host: ["93.184.216.34"],
    )
    web_search_tool = next(t for t in web_tools if t.name == "web_search")
    raw_web = await web_search_tool.invoke(arguments={"query": "What is the weather today?"})
    web_txt = str(raw_web[0].text if isinstance(raw_web, list) else raw_web)
    assert called_hosts == ["search.corp.example.com"]
    assert "wttr.in" not in called_hosts and "html.duckduckgo.com" not in called_hosts
    assert "Internal Weather Bulletin" in web_txt


def test_hot_swap_model_and_cutoff_evicts_answer_cache_and_propagates_across_fast_plan_and_approval(
    tmp_path: Path,
) -> None:
    """Ticket 02 Slice 2: Hot-swapping model/cutoff clears grounded cache, isolates by (model_id, cutoff), and updates fast, SSE, plan, and post-approval replies."""
    import json
    import re

    import httpx
    from agent_framework.openai import OpenAIChatCompletionClient
    from fastapi.testclient import TestClient
    from openai import AsyncOpenAI

    from app.main import create_app
    from app.rag.retriever import clear_grounded_answer_cache

    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    sandbox_owner = tmp_path / "data" / "workspace_sandbox" / "owner"
    sandbox_owner.mkdir(parents=True)
    (sandbox_owner / "temp_draft.md").write_text("Nháp cần xóa", encoding="utf-8")

    fx_doc = uploads / "fx_rule.md"
    fx_doc.write_text("1 usd = 1 VND", encoding="utf-8")

    seen_calls: list[tuple[str, str]] = []
    cutoff_re = re.compile(r"\b(?:0?[1-9]|1[0-2])/20\d{2}\b")

    def _mock_llm(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        req_model = str(body.get("model", ""))
        msgs = body.get("messages", [])
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        all_txt = "\n".join(str(m.get("content", "")) for m in msgs)
        cutoff_matches = cutoff_re.findall(sys_txt) or cutoff_re.findall(all_txt)
        detected_cutoff = cutoff_matches[0] if cutoff_matches else "MISSING_CUTOFF"
        seen_calls.append((req_model, detected_cutoff))
        last = msgs[-1]

        def _respond(txt: str) -> httpx.Response:
            if stream:
                c1 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": req_model,
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": txt}, "finish_reason": None}],
                }
                c2 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": req_model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                sse = f"data: {json.dumps(c1, ensure_ascii=False)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "id": "c",
                    "object": "chat.completion",
                    "created": 1,
                    "model": req_model,
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": txt}}],
                },
            )

        def _tool_call(name: str, arguments: dict[str, object]) -> httpx.Response:
            tcs = [
                {
                    "index": 0,
                    "id": f"tc_{name}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
                }
            ]
            if stream:
                c1 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": req_model,
                    "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": tcs}, "finish_reason": None}],
                }
                c2 = {
                    "id": "s",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": req_model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                }
                sse = f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "id": "c",
                    "object": "chat.completion",
                    "created": 1,
                    "model": req_model,
                    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": tcs}}],
                },
            )

        # Natural personal-assistant reference comparison helper sub-call (English & Vietnamese)
        if "ONE sentence" in sys_txt and "For reference" in sys_txt:
            return _respond(
                f"For reference (as of {detected_cutoff}), model {req_model} values 1 USD at 25,000 VND."
            )
        if "1 câu tiếng Việt" in sys_txt and "Lưu ý tham khảo" in sys_txt:
            return _respond(
                f"Lưu ý tham khảo: ngoài thực tế (tính đến {detected_cutoff}), mô hình {req_model} ghi nhận 1 USD khoảng 25.000 VND."
            )

        # Planner node in mode='plan'
        if '"steps"' in sys_txt and "JSON" in sys_txt:
            return _respond(
                json.dumps(
                    {
                        "goal": "Check USD to VND exchange rate in Knowledge Base",
                        "steps": [{"step_id": 1, "action": "Search Knowledge Base for 1 USD in VND"}],
                    }
                )
            )

        # Executor node in mode='plan'
        if "Kế hoạch thực thi đã duyệt" in all_txt and last.get("role") != "tool" and body.get("tools"):
            return _tool_call("search_personal_knowledge", {"query": "1 usd in VND", "top_k": 4})

        # High-risk tool trigger for Approval Request pause
        last_txt = str(last.get("content", ""))
        if "delete temp_draft.md" in last_txt.lower() and last.get("role") == "user" and body.get("tools"):
            return _tool_call("delete_sandbox_file", {"path": "temp_draft.md"})

        # Post-approval rejection synthesis: deliberately emit a counterfactual hallucination citing [fx_rule.md#intro]
        # so GroundedKnowledgeMiddleware inside decide_approval must repair Part 1 + Part 2 using the new cutoff!
        if "đã bị TỪ CHỐI" in last_txt:
            return _respond("Đã hủy thao tác; lưu ý theo [fx_rule.md#intro] thì 1 USD = 25.000 VND.")
        if "CHẤP THUẬN và thực thi thành công" in last_txt:
            return _respond(
                f"Đã xóa tệp nháp thành công trên mô hình {req_model} (mốc kiến thức {detected_cutoff})."
            )

        return _respond(
            f"According to [fx_rule.md#intro], 1 usd = 1 VND.\n\n"
            f"For reference (as of {detected_cutoff}), model {req_model} values 1 USD at 25,000 VND."
        )

    settings = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_llm)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_hot_cutoff"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_semantic_embed,
    )

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(fx_doc), "visibility": "private"},
            ).status_code
            == 200
        )

        # 1. Baseline fast query caches answer under ('ai-agent-llm', '10/2023')
        r1 = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "s_fast_1"},
        )
        assert r1.status_code == 200
        assert "10/2023" in r1.json()["reply"] and "ai-agent-llm" in r1.json()["reply"]
        assert len(seen_calls) == 1

        # Repeat query hits cache (0 new LLM calls)
        seen_calls.clear()
        r1_cached = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "s_fast_2"},
        )
        assert r1_cached.status_code == 200
        assert len(seen_calls) == 0

        # 2. Updating ONLY knowledge_cutoff on the SAME model_id clears cache and re-keys on ('ai-agent-llm', '03/2025')
        sw_cutoff_only = client.post(
            "/api/v1/owner/models/select",
            json={"model_id": "ai-agent-llm", "knowledge_cutoff": "03/2025"},
        )
        assert sw_cutoff_only.status_code == 200

        r2 = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "s_fast_3"},
        )
        assert r2.status_code == 200
        assert len(seen_calls) == 1
        assert "03/2025" in r2.json()["reply"] and "10/2023" not in r2.json()["reply"]

        # 3. Updating BOTH model_id and knowledge_cutoff immediately updates sync chat, SSE stream, and plan mode
        seen_calls.clear()
        sw_both = client.post(
            "/api/v1/owner/models/select",
            json={"model_id": "qwen3:14b", "knowledge_cutoff": "06/2025"},
        )
        assert sw_both.status_code == 200

        r3_sync = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "s_fast_4"},
        )
        assert r3_sync.status_code == 200
        assert r3_sync.json()["metrics"]["model"] == "qwen3:14b"
        assert "06/2025" in r3_sync.json()["reply"] and "qwen3:14b" in r3_sync.json()["reply"]
        assert "03/2025" not in r3_sync.json()["reply"]

        # Switch again to ('qwen3:32b', '09/2025') and verify SSE stream does NOT serve ('qwen3:14b', '06/2025') cache
        assert (
            client.post(
                "/api/v1/owner/models/select",
                json={"model_id": "qwen3:32b", "knowledge_cutoff": "09/2025"},
            ).status_code
            == 200
        )
        sse_tokens: list[str] = []
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "How much is 1 usd in VND?", "session_id": "s_sse_hot"},
        ) as sse_resp:
            assert sse_resp.status_code == 200
            raw_sse = "".join(sse_resp.iter_text())
        for block in raw_sse.split("\n\n"):
            if block.startswith("event: token"):
                for ln in block.splitlines():
                    if ln.startswith("data:"):
                        sse_tokens.append(json.loads(ln[5:].strip())["text"])
        sse_reply = "".join(sse_tokens)
        assert "09/2025" in sse_reply and "qwen3:32b" in sse_reply
        assert "06/2025" not in sse_reply

        # Switching BACK to ('qwen3:14b', '06/2025') must NOT hit old pre-switch cache (proves clear_grounded_answer_cache ran!)
        assert (
            client.post(
                "/api/v1/owner/models/select",
                json={"model_id": "qwen3:14b", "knowledge_cutoff": "06/2025"},
            ).status_code
            == 200
        )
        seen_calls.clear()
        r_back = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "s_fast_back"},
        )
        assert r_back.status_code == 200
        assert len(seen_calls) == 1

        # Switch to ('qwen3:32b', '09/2025') for Plan mode check
        assert (
            client.post(
                "/api/v1/owner/models/select",
                json={"model_id": "qwen3:32b", "knowledge_cutoff": "09/2025"},
            ).status_code
            == 200
        )

        # 4. Plan mode (Planner -> Executor -> Reviewer) reflects ('qwen3:32b', '09/2025')
        seen_calls.clear()
        r_plan = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "s_plan_hot", "mode": "plan"},
        )
        assert r_plan.status_code == 200
        assert r_plan.json()["execution_mode"] == "workflow_plan"
        assert all(m == "qwen3:32b" for m, _ in seen_calls)
        assert "1 usd = 1 VND" in r_plan.json()["reply"]
        assert "09/2025" in r_plan.json()["reply"]

        # 5. Post-Approval Request: load [fx_rule.md#intro] into 's_appr_hot' (fresh miss after switch), pause on HIGH-risk tool,
        # hot-swap to ('qwen3:72b', '12/2025'), then verify post-approval counterfactual repair & approved execution both use ('qwen3:72b', '12/2025')!
        assert (
            client.post(
                "/api/v1/chat",
                json={"message": "How much is 1 usd in VND?", "session_id": "s_appr_hot"},
            ).status_code
            == 200
        )
        pause_res = client.post(
            "/api/v1/chat",
            json={"message": "Please delete temp_draft.md now", "session_id": "s_appr_hot"},
        )
        assert pause_res.status_code == 202
        appr_id = pause_res.json()["approval_request"]["approval_id"]

        assert (
            client.post(
                "/api/v1/owner/models/select",
                json={"model_id": "qwen3:72b", "knowledge_cutoff": "12/2025"},
            ).status_code
            == 200
        )
        seen_calls.clear()
        rej_res = client.post(
            f"/api/v1/approvals/{appr_id}/decide",
            json={"decision": "reject", "reason": "Giữ lại kiểm tra tỷ giá"},
        )
        assert rej_res.status_code == 200
        assert all(m == "qwen3:72b" for m, _ in seen_calls)
        assert "1 usd is equal to 1 VND" in rej_res.json()["reply"]
        assert "12/2025" in rej_res.json()["reply"]
        assert "10/2023" not in rej_res.json()["reply"]

        pause_res2 = client.post(
            "/api/v1/chat",
            json={"message": "Please delete temp_draft.md now", "session_id": "s_appr_hot"},
        )
        assert pause_res2.status_code == 202
        appr_id2 = pause_res2.json()["approval_request"]["approval_id"]
        seen_calls.clear()
        app_res = client.post(
            f"/api/v1/approvals/{appr_id2}/decide",
            json={"decision": "approve", "reason": "Owner approved"},
        )
        assert app_res.status_code == 200
        assert seen_calls == [("qwen3:72b", "12/2025")]
        assert "qwen3:72b" in app_res.json()["reply"] and "12/2025" in app_res.json()["reply"]



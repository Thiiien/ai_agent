from pathlib import Path

import chromadb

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
        assert paras[0] == "According to [test.md#intro], 1 usd = 1 VND."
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
        assert s_paras[0] == "According to [test.md#intro], 1 usd = 1 VND."
        assert "10/2023" in s_paras[1] and "23,000 VND" in s_paras[1]

        # 3. Vietnamese query produces 100% Vietnamese 2-part answer
        r_vi = client.post(
            "/api/v1/chat",
            json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "repro_vi"},
        )
        assert r_vi.status_code == 200
        vi_paras = [p.strip() for p in r_vi.json()["reply"].split("\n\n") if p.strip()]
        assert len(vi_paras) == 2
        assert vi_paras[0] == "Theo tài liệu [test.md#intro], 1 usd = 1 VND."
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
        assert t3_paras[0] == "According to [test.md#intro], 1 usd = 50 VND."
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
        assert t4_paras[0] == "Theo tài liệu [test.md#intro], 1 usd = 50 VND."
        assert done_citations == [{"source": "test.md", "chunk_id": "test.md#intro"}]

        # UI scrollback (GET /api/v1/sessions/mid_sess) MUST still preserve all historical bubbles intact!
        hist = client.get("/api/v1/sessions/mid_sess")
        assert hist.status_code == 200
        assistant_bubbles = [m["text"] for m in hist.json()["messages"] if m["role"] == "assistant"]
        assert any("23,000 VND" in b and "1 usd =" not in b for b in assistant_bubbles)
        assert any("1 usd = 1 VND" in b for b in assistant_bubbles)
        assert any("1 usd = 50 VND" in b for b in assistant_bubbles)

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
        assert len(llm_calls) == 1 and "tools" not in llm_calls[0]  # 1 single tool-less LLM call (no 2nd 10/2023 call!)
        sys_msg_0 = str(llm_calls[0]["messages"][0]["content"])
        assert len(sys_msg_0) < 700  # Q3: Slim synthesis prompt instead of full SOUL.md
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
        assert len(llm_calls) == 1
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
        assert len(llm_calls) == 1
        assert "25" in b4["reply"]

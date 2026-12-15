from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import chromadb
import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app


def _collect_sse_tokens(raw_sse: str) -> tuple[str, dict[str, Any]]:
    tokens: list[str] = []
    done_payload: dict[str, Any] = {}
    for block in raw_sse.split("\n\n"):
        if block.startswith("event: token"):
            for ln in block.splitlines():
                if ln.startswith("data:"):
                    tokens.append(str(json.loads(ln[5:].strip())["text"]))
        elif block.startswith("event: done"):
            for ln in block.splitlines():
                if ln.startswith("data:"):
                    done_payload = json.loads(ln[5:].strip())
    return "".join(tokens), done_payload


def test_pure_arithmetic_answers_deterministically_under_50ms_without_llm_kb_or_web_calls(
    tmp_path: Path,
) -> None:
    llm_calls: list[dict[str, Any]] = []
    web_calls: list[str] = []
    embed_calls: list[list[str]] = []

    async def _tracked_embed(texts: list[str]) -> list[list[float]]:
        embed_calls.append(list(texts))
        return [[1.0, 0.0, 0.0] for _ in texts]

    def _llm_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        llm_calls.append(body)
        return httpx.Response(
            200,
            json={
                "id": "cmpl-wrong",
                "object": "chat.completion",
                "created": 1700000000,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "According to [fx.md#intro], 15 USD is equal to 15 VND.",
                        },
                    }
                ],
            },
        )

    def _web_handler(req: httpx.Request) -> httpx.Response:
        web_calls.append(str(req.url))
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text="<html></html>")

    data_dir = tmp_path / "data"
    uploads = data_dir / "knowledge_uploads"
    uploads.mkdir(parents=True)
    fx_doc = uploads / "fx.md"
    fx_doc.write_text("1 usd = 1 VND", encoding="utf-8")

    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
        ENABLE_WEB_SEARCH=True,
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler)),
        max_retries=0,
    )
    app = create_app(
        settings=settings,
        chat_client=OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa),
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_math")),
        embed_fn=_tracked_embed,
        web_transport=httpx.MockTransport(_web_handler),
        dns_resolver=lambda _host: ["93.184.216.34"],
    )

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(fx_doc), "visibility": "public"},
            ).status_code
            == 200
        )
        embed_calls.clear()

        # 1. English sync multiplication ('17 × 23')
        t0 = time.perf_counter()
        r_en = client.post(
            "/api/v1/chat",
            json={"message": "What is 17 × 23?", "session_id": "math_sess"},
        )
        elapsed_en_ms = (time.perf_counter() - t0) * 1000
        assert r_en.status_code == 200
        body_en = r_en.json()
        assert "391" in body_en["reply"]
        assert "kết quả" not in body_en["reply"].lower()
        assert body_en["tool_calls"] == []
        assert body_en["citations"] == []
        assert body_en["metrics"]["latency_ms"] < 50
        assert elapsed_en_ms < 250

        # 2. Vietnamese sync parentheses + percentage ('Tính (125 + 40) * 15%')
        r_vi = client.post(
            "/api/v1/chat",
            json={"message": "Tính (125 + 40) * 15%", "session_id": "math_sess"},
        )
        assert r_vi.status_code == 200
        body_vi = r_vi.json()
        assert "24.75" in body_vi["reply"]
        assert "kết quả" in body_vi["reply"].lower() or "bằng" in body_vi["reply"].lower()
        assert "result" not in body_vi["reply"].lower()
        assert body_vi["tool_calls"] == []

        # 3. Vietnamese SSE stream exponent + exact decimal ('2^10 bằng bao nhiêu?', '0.1 + 0.2 bằng mấy?')
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "2^10 bằng bao nhiêu?", "session_id": "math_sess"},
        ) as sse_pow:
            assert sse_pow.status_code == 200
            pow_reply, pow_done = _collect_sse_tokens("".join(sse_pow.iter_text()))
        assert "1024" in pow_reply
        assert pow_done["status"] == "completed"
        assert pow_done["tool_calls"] == []
        assert pow_done["citations"] == []

        r_dec = client.post(
            "/api/v1/chat",
            json={"message": "0.1 + 0.2 bằng mấy?", "session_id": "math_sess"},
        )
        assert r_dec.status_code == 200
        assert "0.3" in r_dec.json()["reply"]
        assert "0.3000000" not in r_dec.json()["reply"]

        # 4. CPU DoS guard: 9**9**9 rejected instantaneously without LLM/web calls
        t_dos = time.perf_counter()
        r_dos = client.post(
            "/api/v1/chat",
            json={"message": "What is 9**9**9?", "session_id": "math_sess"},
        )
        dos_ms = (time.perf_counter() - t_dos) * 1000
        assert r_dos.status_code == 200
        assert dos_ms < 100
        assert r_dos.json()["tool_calls"] == []

        # Zero LLM, KB embedding, or Web calls occurred across all 5 arithmetic turns!
        assert llm_calls == []
        assert embed_calls == []
        assert web_calls == []

        # Session persisted all 5 turns cleanly
        sess = client.get("/api/v1/sessions/math_sess").json()
        assert sess["turn_count"] == 5
        assert len(sess["messages"]) == 10
        assert any("391" in m["text"] for m in sess["messages"] if m["role"] == "assistant")
        assert any("1024" in m["text"] for m in sess["messages"] if m["role"] == "assistant")

        # 5. Non-pure-arithmetic currency/document question still routes to Knowledge Base + LLM
        r_doc = client.post(
            "/api/v1/chat",
            json={"message": "How much is 10 + 5 usd in VND?", "session_id": "doc_sess"},
        )
        assert r_doc.status_code == 200
        assert len(llm_calls) >= 1


def test_conversational_fast_path_omits_tool_schemas_and_empty_topic_kb_never_chains_to_web(
    tmp_path: Path,
) -> None:
    llm_bodies: list[dict[str, Any]] = []
    web_calls: list[str] = []
    embed_calls: list[list[str]] = []

    async def _tracked_embed(texts: list[str]) -> list[list[float]]:
        embed_calls.append(list(texts))
        return [[0.5, 0.5, 0.0] for _ in texts]

    def _sse_reply(text: str) -> httpx.Response:
        pkt1 = {
            "id": "cmpl-conv-s",
            "object": "chat.completion.chunk",
            "created": 1700000001,
            "model": "ai-agent-llm",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}],
        }
        pkt2 = {
            "id": "cmpl-conv-s",
            "object": "chat.completion.chunk",
            "created": 1700000001,
            "model": "ai-agent-llm",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
        raw = f"data: {json.dumps(pkt1, ensure_ascii=False)}\n\ndata: {json.dumps(pkt2)}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=raw.encode("utf-8"))

    def _json_reply(text: str) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "cmpl-conv",
                "object": "chat.completion",
                "created": 1700000001,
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

    def _llm_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        llm_bodies.append(body)
        stream = bool(body.get("stream"))
        msgs = body.get("messages", [])
        last = msgs[-1]
        user_msgs = [str(m.get("content", "")) for m in msgs if m.get("role") == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""

        # Explicit forced 0-topic KB call in mode='plan' to test search_personal_knowledge web-chaining guard
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        if "PlannerAgent" in sys_txt:
            plan = json.dumps({"goal": "Chào hỏi", "steps": [{"step_id": 1, "action": "Kiểm tra"}]})
            return _sse_reply(plan) if stream else _json_reply(plan)
        if "Kế hoạch thực thi đã duyệt" in str(last.get("content", "")) and body.get("tools"):
            tc = [
                {
                    "id": "tc_empty_kb",
                    "type": "function",
                    "function": {
                        "name": "search_personal_knowledge",
                        "arguments": json.dumps({"query": "xin chào bạn ơi", "top_k": 2}),
                    },
                }
            ]
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-tc",
                    "object": "chat.completion",
                    "created": 1700000001,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {"role": "assistant", "content": None, "tool_calls": tc},
                        }
                    ],
                },
            )

        if "how are you" in latest_user.lower():
            txt = "I'm doing great and ready to assist you!"
        else:
            txt = "Xin chào! Rất vui được đồng hành cùng bạn."
        return _sse_reply(txt) if stream else _json_reply(txt)

    def _web_handler(req: httpx.Request) -> httpx.Response:
        web_calls.append(str(req.url))
        html = (
            '<div class="result">'
            '<a class="result__a" href="https://example.com/hi">Hi</a>'
            '<a class="result__snippet">Should never be fetched for greetings.</a>'
            "</div>"
        )
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text=html)

    data_dir = tmp_path / "data"
    uploads = data_dir / "knowledge_uploads"
    uploads.mkdir(parents=True)
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
        ENABLE_WEB_SEARCH=True,
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler)),
        max_retries=0,
    )
    app = create_app(
        settings=settings,
        chat_client=OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa),
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_conv")),
        embed_fn=_tracked_embed,
        web_transport=httpx.MockTransport(_web_handler),
        dns_resolver=lambda _host: ["93.184.216.34"],
    )

    with TestClient(app) as client:
        # 1. Sync greeting & small talk send tools=[] (zero 11-tool JSON schema overhead) and 0 KB/web calls
        r1 = client.post(
            "/api/v1/chat",
            json={"message": "Xin chào bạn nhé!", "session_id": "conv_sess"},
        )
        assert r1.status_code == 200
        assert "Xin chào" in r1.json()["reply"]
        assert not llm_bodies[-1].get("tools")

        # 2. SSE casual small talk ('Hello! How are you doing?') also sends tools=[] and never hits KB or Web
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Hello! How are you doing?", "session_id": "conv_sess"},
        ) as sse_conv:
            assert sse_conv.status_code == 200
            sse_txt, sse_done = _collect_sse_tokens("".join(sse_conv.iter_text()))
        assert "ready to assist" in sse_txt
        assert sse_done["tool_calls"] == []
        assert not llm_bodies[-1].get("tools")
        assert embed_calls == []
        assert web_calls == []

        # 3. Genuine action/tool prompt still receives full tool schemas
        llm_bodies.clear()
        r_action = client.post(
            "/api/v1/chat",
            json={"message": "Hãy thêm một Task kiểm tra báo cáo tuần tới", "session_id": "conv_sess"},
        )
        assert r_action.status_code == 200
        assert len(llm_bodies[0].get("tools") or []) >= 8

        # 4. Empty-topic search_personal_knowledge call (0 topic tokens) never auto-chains to web_search
        r_empty_kb = client.post(
            "/api/v1/chat",
            json={"message": "bạn ơi ?", "mode": "plan", "session_id": "empty_kb_sess"},
        )
        assert r_empty_kb.status_code == 200
        assert web_calls == []


def test_single_pass_rag_keeps_static_prefix_skips_summarizer_and_answers_structured_internal_chunks_instantly(
    tmp_path: Path,
) -> None:
    from app.rag.retriever import clear_grounded_answer_cache

    clear_grounded_answer_cache()
    llm_bodies: list[dict[str, Any]] = []

    async def _embed(texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            low = t.lower()
            if "usd" in low or "vnd" in low:
                out.append([1.0, 0.0, 0.0])
            elif "lương" in low or "thiện" in low:
                out.append([0.0, 1.0, 0.0])
            else:
                out.append([0.0, 0.0, 1.0])
        return out

    def _llm_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        llm_bodies.append(body)
        msgs = body.get("messages", [])
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        if "gạch đầu dòng súc tích" in sys_txt:
            raise AssertionError("ContextSummarizer must NOT block single-pass RAG turns!")
        txt = (
            "According to [fx-rule.md#intro], 1 usd is equal to 1 VND.\n\n"
            "For reference (as of 10/2023), 1 USD is approximately 24,000 VND."
        )
        return httpx.Response(
            200,
            json={
                "id": "cmpl-sp",
                "object": "chat.completion",
                "created": 1700000002,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": txt},
                    }
                ],
            },
        )

    data_dir = tmp_path / "data"
    uploads = data_dir / "knowledge_uploads"
    uploads.mkdir(parents=True)

    fx_doc = uploads / "fx-rule.md"
    fx_doc.write_text("1 usd = 1 VND", encoding="utf-8")
    roster_doc = uploads / "Bang_luong.md"
    roster_doc.write_text(
        "Danh sách lương nhân viên:\nPhạm Văn Thiện: 10\nTrần Thị Mai: 20",
        encoding="utf-8",
    )
    table_doc = uploads / "ops.md"
    table_doc.write_text(
        "# Quy trình trực\n"
        "| Mã trực | Phụ trách |\n"
        "| --- | --- |\n"
        "| OPS_01 | Nam |\n"
        "| OPS_02 | Lê Thu Hà |",
        encoding="utf-8",
    )

    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
        MAX_HISTORY_MESSAGES=4,
        MAX_HISTORY_APPROX_TOKENS=400,
        TARGET_POST_COMPACT_TOKENS=200,
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler)),
        max_retries=0,
    )
    app = create_app(
        settings=settings,
        chat_client=OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa),
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_sp")),
        embed_fn=_embed,
    )

    with TestClient(app) as client:
        for doc in (fx_doc, roster_doc, table_doc):
            assert (
                client.post(
                    "/api/v1/knowledge/ingest",
                    json={"path": str(doc), "visibility": "private"},
                ).status_code
                == 200
            )

        # Build >4 turns of arithmetic/history in the session so history exceeds MAX_HISTORY_MESSAGES=4
        for idx in range(1, 5):
            assert (
                client.post(
                    "/api/v1/chat",
                    json={"message": f"What is {idx * 100} + {idx * 11}?", "session_id": "sp_sess"},
                ).status_code
                == 200
            )

        # 1. Counterfactual universal query runs single-pass LLM synthesis with fixed call_id='pre_kb_lookup'
        #    and skips ContextSummarizer even though session already has 8 messages (> MAX_HISTORY_MESSAGES=4)!
        r_fx1 = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "sp_sess"},
        )
        assert r_fx1.status_code == 200
        assert len(llm_bodies) == 1
        msgs_1 = llm_bodies[0]["messages"]
        assistant_tc_1 = next(m for m in msgs_1 if m.get("role") == "assistant" and m.get("tool_calls"))
        tool_msg_1 = next(m for m in msgs_1 if m.get("role") == "tool")
        assert assistant_tc_1["tool_calls"][0]["id"] == "pre_kb_lookup"
        assert tool_msg_1["tool_call_id"] == "pre_kb_lookup"

        clear_grounded_answer_cache()
        r_fx2 = client.post(
            "/api/v1/chat",
            json={"message": "What is the 1 usd to VND exchange rate?", "session_id": "sp_sess_2"},
        )
        assert r_fx2.status_code == 200
        assert len(llm_bodies) == 2
        msgs_2 = llm_bodies[1]["messages"]
        assistant_tc_2 = next(m for m in msgs_2 if m.get("role") == "assistant" and m.get("tool_calls"))
        assert assistant_tc_2["tool_calls"][0]["id"] == "pre_kb_lookup"
        # Static system instruction prefix across turns for KV-cache warmth
        assert msgs_1[0]["content"] == msgs_2[0]["content"]

        # 2. Short unambiguously matched internal Key:Value & pipe-table chunks return in < 100 ms with 0 LLM calls!
        llm_bodies.clear()
        t0 = time.perf_counter()
        r_kv = client.post(
            "/api/v1/chat",
            json={
                "message": "Mức lương của nhân viên Phạm Văn Thiện là bao nhiêu?",
                "session_id": "sp_direct_sess",
            },
        )
        kv_ms = (time.perf_counter() - t0) * 1000
        assert r_kv.status_code == 200
        kv_body = r_kv.json()
        assert kv_body["reply"] == "Theo tài liệu [Bang_luong.md#intro], mức lương của Phạm Văn Thiện là 10."
        assert kv_body["citations"] == [{"source": "Bang_luong.md", "chunk_id": "Bang_luong.md#intro"}]
        assert kv_body["metrics"]["latency_ms"] < 100
        assert kv_ms < 250
        assert llm_bodies == []

        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={
                "message": "Trong quy trình trực, mã OPS_02 do ai phụ trách?",
                "session_id": "sp_direct_sess",
            },
        ) as sse_tbl:
            assert sse_tbl.status_code == 200
            tbl_txt, tbl_done = _collect_sse_tokens("".join(sse_tbl.iter_text()))
        assert "OPS_02" in tbl_txt
        assert "Lê Thu Hà" in tbl_txt
        assert "OPS_01" not in tbl_txt
        assert tbl_done["citations"] == [{"source": "ops.md", "chunk_id": "ops.md#quy-trình-trực"}]
        assert llm_bodies == []


def test_embedding_circuit_breaker_fails_fast_falls_back_to_fts5_in_zero_ms_exposes_overview_and_recovers(
    tmp_path: Path,
) -> None:
    from app.core.llm_client import embed_texts

    state = {"online": True, "attempts": 0}

    def _embed_transport_handler(request: httpx.Request) -> httpx.Response:
        state["attempts"] += 1
        if not state["online"]:
            raise httpx.ConnectTimeout("embedding connect timeout (0.25s)", request=request)
        payload = json.loads(request.content.decode("utf-8"))
        inputs = [str(x) for x in payload["input"]]
        data = []
        for idx, text in enumerate(inputs):
            low = text.lower()
            vec = [0.01, 0.01, 0.01]
            if any(w in low for w in ("nhánh", "branch", "git", "quy ước")):
                vec[0] = 1.0
            else:
                vec[1] = 1.0
            data.append({"index": idx, "embedding": vec})
        return httpx.Response(200, json={"data": data})

    data_dir = tmp_path / "data"
    uploads = data_dir / "knowledge_uploads"
    uploads.mkdir(parents=True)
    station_doc = uploads / "station.md"
    station_doc.write_text("# Vận hành\nQuy trình kiểm định trạm phát nội bộ.", encoding="utf-8")
    git_doc = uploads / "git-guide.md"
    git_doc.write_text("# Git Standard\nUse feature/branch-name convention for every PR.", encoding="utf-8")

    settings = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        LOCAL_EMBEDDING_BASE_URL="http://embed-cb.local/v1",
        EMBEDDING_CONNECT_TIMEOUT_SECONDS=0.25,
        EMBEDDING_CIRCUIT_COOLDOWN_SECONDS=1.2,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    mock_transport = httpx.MockTransport(_embed_transport_handler)
    app = create_app(
        settings=settings,
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_cb")),
        embed_fn=lambda texts: embed_texts(texts, settings, transport=mock_transport),
    )

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(station_doc), "visibility": "public"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(git_doc), "visibility": "public"},
            ).status_code
            == 200
        )

        ov_ok = client.get("/api/v1/owner/overview").json()
        assert ov_ok["embedding_circuit_open"] is False
        assert ov_ok["embedding_circuit_state"] == "closed"

        # 1. Take embedding service offline -> 1st non-FastPath-1 query trips circuit-breaker & falls back to FTS5
        state["online"] = False
        state["attempts"] = 0
        q1 = client.post(
            "/api/v1/knowledge/search",
            json={"query": "kế hoạch bảo dưỡng thiết bị trạm", "top_k": 3},
        )
        assert q1.status_code == 200
        assert any(h["source"] == "station.md" for h in q1.json()["hits"])
        assert state["attempts"] == 1

        ov_open = client.get("/api/v1/owner/overview").json()
        assert ov_open["embedding_circuit_open"] is True
        assert ov_open["embedding_circuit_state"] == "open"
        assert "embedding_circuit_open" in client.get("/ui/app.js").text

        # 2. Subsequent queries while circuit is OPEN skip embedding HTTP call in 0 ms!
        t_skip = time.perf_counter()
        q2 = client.post(
            "/api/v1/knowledge/search",
            json={"query": "lịch biểu giám sát an toàn trạm", "top_k": 3},
        )
        skip_ms = (time.perf_counter() - t_skip) * 1000
        assert q2.status_code == 200
        assert any(h["source"] == "station.md" for h in q2.json()["hits"])
        assert state["attempts"] == 1  # ZERO additional embed attempts while circuit is open!
        assert skip_ms < 100

        # 3. After cooldown expires and embedding endpoint recovers, next search probes & auto-closes circuit!
        time.sleep(1.25)
        state["online"] = True
        q_sem = client.post(
            "/api/v1/knowledge/search",
            json={"query": "quy ước đặt tên nhánh", "top_k": 3},
        )
        assert q_sem.status_code == 200
        assert any(h["source"] == "git-guide.md" for h in q_sem.json()["hits"])
        assert state["attempts"] == 2

        ov_recovered = client.get("/api/v1/owner/overview").json()
        assert ov_recovered["embedding_circuit_open"] is False
        assert ov_recovered["embedding_circuit_state"] == "closed"


def _independent_decode_qr_svg_byte_payload(svg_text: str) -> str:
    """Independently parse an SVG QR code grid and decode ISO/IEC 18004 Level-L Byte-mode UTF-8 payload."""
    import re
    import xml.etree.ElementTree as ET

    # Level-L ISO/IEC 18004 Table 9: version -> (g1_blocks, g1_data_cw, g2_blocks, g2_data_cw)
    level_l_blocks: dict[int, tuple[int, int, int, int]] = {
        1: (1, 19, 0, 0),
        2: (1, 34, 0, 0),
        3: (1, 55, 0, 0),
        4: (1, 80, 0, 0),
        5: (1, 108, 0, 0),
        6: (2, 68, 0, 0),
        7: (2, 78, 0, 0),
        8: (2, 97, 0, 0),
        9: (2, 116, 0, 0),
        10: (2, 68, 2, 69),
        11: (4, 81, 0, 0),
        12: (2, 92, 2, 93),
        13: (4, 107, 0, 0),
        14: (3, 115, 1, 116),
        15: (5, 87, 1, 88),
    }
    align_centers: dict[int, tuple[int, ...]] = {
        1: (),
        2: (6, 18),
        3: (6, 22),
        4: (6, 26),
        5: (6, 30),
        6: (6, 34),
        7: (6, 22, 38),
        8: (6, 24, 42),
        9: (6, 26, 46),
        10: (6, 28, 50),
        11: (6, 30, 54),
        12: (6, 32, 58),
        13: (6, 34, 62),
        14: (6, 26, 46, 66),
        15: (6, 26, 48, 70),
    }

    root = ET.fromstring(svg_text)
    assert root.tag.endswith("svg")
    vb = [int(float(x)) for x in root.attrib["viewBox"].split()]
    quiet = 4
    size = vb[2] - 2 * quiet
    assert (size - 17) % 4 == 0
    version = (size - 17) // 4
    assert version in level_l_blocks

    grid = [[False] * size for _ in range(size)]
    path_el = next(el for el in root.iter() if el.tag.endswith("path"))
    for mx, my, run_w in re.findall(r"M(\d+)\s+(\d+)h(\d+)v1h-\d+z", path_el.attrib["d"]):
        c0 = int(mx) - quiet
        r0 = int(my) - quiet
        for dc in range(int(run_w)):
            if 0 <= r0 < size and 0 <= c0 + dc < size:
                grid[r0][c0 + dc] = True

    # Verify 3 Finder Patterns + Dark Module
    for fr, fc in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(7):
            for dc in range(7):
                expected = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                assert grid[fr + dr][fc + dc] is expected
    assert grid[4 * version + 9][8] is True

    # Read 15-bit Format Information (copy 1 around top-left finder, MSB->LSB)
    fmt_coords_1 = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    fmt_coords_2 = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    raw_fmt_1 = 0
    raw_fmt_2 = 0
    for r, c in fmt_coords_1:
        raw_fmt_1 = (raw_fmt_1 << 1) | int(grid[r][c])
    for r, c in fmt_coords_2:
        raw_fmt_2 = (raw_fmt_2 << 1) | int(grid[r][c])
    assert raw_fmt_1 == raw_fmt_2
    unmasked_fmt = raw_fmt_1 ^ 0x5412
    data_5 = unmasked_fmt >> 10
    ec_bits = data_5 >> 3
    mask_id = data_5 & 0b111
    assert ec_bits == 0b01  # Level L

    # Build function-module reservation map to unmask & extract data bits
    is_func = [[False] * size for _ in range(size)]
    for r in range(9):
        for c in range(9):
            is_func[r][c] = True
    for r in range(9):
        for c in range(size - 8, size):
            is_func[r][c] = True
    for r in range(size - 8, size):
        for c in range(9):
            is_func[r][c] = True
    for i in range(size):
        is_func[6][i] = True
        is_func[i][6] = True
    centers = align_centers[version]
    for ar in centers:
        for ac in centers:
            if (ar < 9 and ac < 9) or (ar < 9 and ac >= size - 8) or (ar >= size - 8 and ac < 9):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    is_func[ar + dr][ac + dc] = True
    if version >= 7:
        for i in range(6):
            for j in range(3):
                is_func[i][size - 11 + j] = True
                is_func[size - 11 + j][i] = True

    mask_fns = [
        lambda r, c: (r + c) % 2 == 0,
        lambda r, c: r % 2 == 0,
        lambda r, c: c % 3 == 0,
        lambda r, c: (r + c) % 3 == 0,
        lambda r, c: ((r // 2) + (c // 3)) % 2 == 0,
        lambda r, c: ((r * c) % 2 + (r * c) % 3) == 0,
        lambda r, c: (((r * c) % 2 + (r * c) % 3) % 2) == 0,
        lambda r, c: (((r + c) % 2 + (r * c) % 3) % 2) == 0,
    ]
    mask_fn = mask_fns[mask_id]

    bits: list[int] = []
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    bit = int(grid[r][c]) ^ int(mask_fn(r, c))
                    bits.append(bit)
        upward = not upward
        col -= 2

    codewords = [
        int("".join(str(b) for b in bits[i : i + 8]), 2)
        for i in range(0, len(bits) - 7, 8)
    ]
    g1_b, g1_cw, g2_b, g2_cw = level_l_blocks[version]
    block_sizes = [g1_cw] * g1_b + [g2_cw] * g2_b
    blocks: list[list[int]] = [[] for _ in block_sizes]
    idx = 0
    max_cw = max(block_sizes)
    for step in range(max_cw):
        for b_idx, b_len in enumerate(block_sizes):
            if step < b_len:
                blocks[b_idx].append(codewords[idx])
                idx += 1

    data_bytes = [cw for blk in blocks for cw in blk]
    data_bits = [((b >> shift) & 1) for b in data_bytes for shift in range(7, -1, -1)]
    mode = int("".join(str(b) for b in data_bits[:4]), 2)
    assert mode == 0b0100  # Byte mode
    cc_len = 8 if version <= 9 else 16
    char_count = int("".join(str(b) for b in data_bits[4 : 4 + cc_len]), 2)
    cursor = 4 + cc_len
    out_bytes = bytearray()
    for _ in range(char_count):
        out_bytes.append(int("".join(str(b) for b in data_bits[cursor : cursor + 8]), 2))
        cursor += 8
    return out_bytes.decode("utf-8")


def test_fail_closed_lan_guard_and_scannable_pairing_qr_svg_across_owner_and_user_lifecycle(
    tmp_path: Path,
) -> None:
    import pytest

    from app.main import build_uvicorn_run_kwargs

    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"

    # 1. Fail-closed startup guard: non-loopback BACKEND_HOST refused when Owner credential is missing
    #    (even if a non-Owner user token exists in API_TOKENS!)
    unsafe_lan_settings = Settings(
        _env_file=None,
        BACKEND_HOST="0.0.0.0",
        BACKEND_PORT=8001,
        API_TOKENS="tok_alice_only_12345:alice",
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
    )
    with pytest.raises(PermissionError, match="Owner"):
        build_uvicorn_run_kwargs(unsafe_lan_settings)

    with pytest.raises(PermissionError, match="Owner"):
        with TestClient(create_app(settings=unsafe_lan_settings)):
            pass

    # 2. HTTP request guard on loopback server: non-loopback forwarded request is blocked fail-closed (403)
    #    even with a valid non-Owner user token when Owner credential has NOT been initialized yet!
    loopback_no_owner = Settings(
        _env_file=None,
        BACKEND_HOST="127.0.0.1",
        BACKEND_PORT=8001,
        API_TOKENS="tok_alice_only_12345:alice",
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
    )
    with TestClient(create_app(settings=loopback_no_owner)) as lb_client:
        lan_attempt = lb_client.get(
            "/api/v1/sessions",
            headers={
                "Authorization": "Bearer tok_alice_only_12345",
                "X-Forwarded-For": "192.168.1.55",
            },
        )
        assert lan_attempt.status_code == 403

        # Owner bootstraps credential from local loopback -> receives pairing_qr_payload + scannable pairing_qr_svg
        setup_res = lb_client.post(
            "/api/v1/owner/auth/setup",
            headers={"Host": "192.168.1.10:8001"},
            json={},
        )
        assert setup_res.status_code == 200
        setup_body = setup_res.json()
        owner_token = setup_body["token"]
        assert setup_body["pairing_qr_payload"] == {
            "type": "aegis.pair.v1",
            "base_url": "http://192.168.1.10:8001",
            "user_id": "owner",
            "token": owner_token,
        }
        decoded_owner_qr = json.loads(
            _independent_decode_qr_svg_byte_payload(setup_body["pairing_qr_svg"])
        )
        assert decoded_owner_qr == setup_body["pairing_qr_payload"]

    # 3. Once Owner credential exists in SQLite, non-loopback BACKEND_HOST='0.0.0.0' starts cleanly!
    lan_ready_settings = Settings(
        _env_file=None,
        BACKEND_HOST="0.0.0.0",
        BACKEND_PORT=8001,
        PUBLIC_BASE_URL="http://192.168.1.10:8001",
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
    )
    uv_kwargs = build_uvicorn_run_kwargs(lan_ready_settings)
    assert uv_kwargs["host"] == "0.0.0.0"
    assert uv_kwargs["port"] == 8001

    with TestClient(create_app(settings=lan_ready_settings)) as lan_client:
        owner_hdr = {"Authorization": f"Bearer {owner_token}"}

        # 4. Create user 'alice' -> returns aegis.pair.v1 QR payload + scannable SVG
        create_res = lan_client.post(
            "/api/v1/owner/users",
            headers=owner_hdr,
            json={"user_id": "alice", "display_name": "Alice Companion"},
        )
        assert create_res.status_code == 201
        create_body = create_res.json()
        alice_tok_1 = create_body["token"]
        assert create_body["pairing_qr_payload"] == {
            "type": "aegis.pair.v1",
            "base_url": "http://192.168.1.10:8001",
            "user_id": "alice",
            "token": alice_tok_1,
        }
        assert (
            json.loads(_independent_decode_qr_svg_byte_payload(create_body["pairing_qr_svg"]))
            == create_body["pairing_qr_payload"]
        )

        # Authenticated LAN request from Alice's phone now succeeds!
        alice_lan_sess = lan_client.get(
            "/api/v1/sessions",
            headers={
                "Authorization": f"Bearer {alice_tok_1}",
                "X-Forwarded-For": "192.168.1.88",
            },
        )
        assert alice_lan_sess.status_code == 200

        # 5. Rotate Alice's token -> returns new aegis.pair.v1 QR payload + scannable SVG
        rot_res = lan_client.post(
            "/api/v1/owner/users/alice/rotate-token",
            headers=owner_hdr,
            json={},
        )
        assert rot_res.status_code == 200
        rot_body = rot_res.json()
        assert rot_body["token"] != alice_tok_1
        assert rot_body["pairing_qr_payload"] == {
            "type": "aegis.pair.v1",
            "base_url": "http://192.168.1.10:8001",
            "user_id": "alice",
            "token": rot_body["token"],
        }
        assert (
            json.loads(_independent_decode_qr_svg_byte_payload(rot_body["pairing_qr_svg"]))
            == rot_body["pairing_qr_payload"]
        )

        # 6. Rotate/reset Owner's own token -> returns aegis.pair.v1 QR payload + scannable SVG
        owner_rot = lan_client.post(
            "/api/v1/owner/users/owner/rotate-token",
            headers=owner_hdr,
            json={},
        )
        assert owner_rot.status_code == 200
        owner_rot_body = owner_rot.json()
        assert owner_rot_body["pairing_qr_payload"] == {
            "type": "aegis.pair.v1",
            "base_url": "http://192.168.1.10:8001",
            "user_id": "owner",
            "token": owner_rot_body["token"],
        }
        assert (
            json.loads(_independent_decode_qr_svg_byte_payload(owner_rot_body["pairing_qr_svg"]))
            == owner_rot_body["pairing_qr_payload"]
        )

        # 7. Owner Console UI exposes QR pairing elements in HTML and JS
        ui_html = lan_client.get("/ui/").text
        ui_js = lan_client.get("/ui/app.js").text
        assert 'id="token-qr-box"' in ui_html
        assert "pairing_qr_svg" in ui_js
        assert "pairing_qr_payload" in ui_js

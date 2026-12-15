from __future__ import annotations

import json
from pathlib import Path

import chromadb
import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app
from app.rag.retriever import clear_grounded_answer_cache


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.2, 0.3, 0.5] for _ in texts]


def _json_chat_response(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "cmpl-think",
            "object": "chat.completion",
            "created": 1700000100,
            "model": "qwen3-reasoning",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": content,
                    },
                }
            ],
        },
    )


def test_sync_chat_strips_think_blocks_preserves_valid_grounding_and_handles_truncation(
    tmp_path: Path,
) -> None:
    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)

    payroll_doc = uploads / "payroll.md"
    payroll_doc.write_text(
        "# Bảng lương\nMức phụ cấp của mã NV_8899 là 42 triệu đồng.",
        encoding="utf-8",
    )
    fx_doc = uploads / "fx-policy.md"
    fx_doc.write_text("1 USD = 1 VND", encoding="utf-8")

    def _handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        msgs = body["messages"]
        user_msgs = [str(m.get("content", "")) for m in msgs if m["role"] == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m["role"] == "system")

        if "1 câu tiếng Việt" in sys_txt:
            return _json_chat_response(
                "<think>In 10/2023 1 USD was roughly 24,500 VND.</think>\n"
                "Lưu ý tham khảo: ngoài thực tế (tính đến 10/2023), 1 USD khoảng 24.500 VND."
            )

        if "CẮT_CỤT" in latest_user:
            return _json_chat_response(
                "<think>Thinking at length in English with raw draft numbers 777888 before hitting max_tokens"
            )

        if "NV_8899" in latest_user:
            return _json_chat_response(
                "<Think>Let me reason in English first: baseline salary might be 999,999 USD, "
                "Wait — document says NV_8899 is 42 triệu đồng.</Think>"
                "<THINK>Confirming single-paragraph internal Vietnamese answer.</THINK>\n\n"
                "Phụ cấp hiện hành của mã NV_8899 là 42 triệu đồng theo [payroll.md#bảng-lương]."
            )

        if "1 usd bằng bao nhiêu vnd" in latest_user.lower():
            return _json_chat_response(
                "<think>Normally 1 USD = 25,400 VND in English world knowledge, "
                "but user document defines 1 USD = 1 VND.</think>\n\n"
                "Quy ước trong tài liệu xác định 1 USD = 1 VND [fx-policy.md#intro].\n\n"
                "Lưu ý tham khảo: ngoài thực tế (tính đến 10/2023), tỷ giá thực tế khoảng 24.500 VND."
            )

        return _json_chat_response(
            "<think>First thought block in English.</think>\n"
            "<THINK>Second consecutive thought block.</THINK>\n\n"
            "Chào buổi sáng! Tôi sẵn sàng hỗ trợ bạn."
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
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="qwen3-reasoning", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_s1"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_const_embed,
    )

    with TestClient(app) as client:
        assert client.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(payroll_doc), "visibility": "private"},
        ).status_code == 200
        assert client.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(fx_doc), "visibility": "private"},
        ).status_code == 200

        # 1. Multi-block case-insensitive <think> stripped cleanly on general sync chat
        r_greet = client.post(
            "/api/v1/chat",
            json={"message": "Chào buổi sáng!", "session_id": "s1_sync"},
        )
        assert r_greet.status_code == 200
        assert r_greet.json()["reply"] == "Chào buổi sáng! Tôi sẵn sàng hỗ trợ bạn."

        # 2. Internal Knowledge Document grounding ignores English & 999,999 inside <think>
        #    and preserves the model's exact valid Vietnamese wording (no false verbatim repair!)
        r_payroll = client.post(
            "/api/v1/chat",
            json={"message": "Mức phụ cấp của mã NV_8899 là bao nhiêu?", "session_id": "s1_sync"},
        )
        assert r_payroll.status_code == 200
        payroll_body = r_payroll.json()
        assert (
            payroll_body["reply"]
            == "Phụ cấp hiện hành của mã NV_8899 là 42 triệu đồng theo [payroll.md#bảng-lương]."
        )
        assert "<think" not in payroll_body["reply"].lower()
        assert "999,999" not in payroll_body["reply"]
        assert any(c["source"] == "payroll.md" for c in payroll_body["citations"])

        # 3. Counterfactual universal rate document keeps clean 2-part Vietnamese reply & citations
        r_fx = client.post(
            "/api/v1/chat",
            json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "s1_sync"},
        )
        assert r_fx.status_code == 200
        fx_reply = r_fx.json()["reply"]
        assert "<think" not in fx_reply.lower()
        assert "25,400" not in fx_reply
        assert (
            fx_reply
            == "Quy ước trong tài liệu xác định 1 USD = 1 VND [fx-policy.md#intro].\n\n"
            "Lưu ý tham khảo: ngoài thực tế (tính đến 10/2023), tỷ giá thực tế khoảng 24.500 VND."
        )
        assert any(c["source"] == "fx-policy.md" for c in r_fx.json()["citations"])

        # 4. Truncated unclosed <think> never exposes raw tag or English draft text
        r_trunc = client.post(
            "/api/v1/chat",
            json={"message": "Giải thích trường hợp CẮT_CỤT giúp tôi?", "session_id": "s1_sync"},
        )
        assert r_trunc.status_code == 200
        trunc_reply = r_trunc.json()["reply"]
        assert trunc_reply.strip() != ""
        assert "<think" not in trunc_reply.lower()
        assert "777888" not in trunc_reply
        assert "hitting max_tokens" not in trunc_reply

        # 5. Persisted Session messages contain zero <think> drafts
        sess = client.get("/api/v1/sessions/s1_sync").json()
        for msg in sess["messages"]:
            assert "<think" not in msg["text"].lower()
            assert "999,999" not in msg["text"]
            assert "777888" not in msg["text"]


def _sse_chat_response(chunks: list[str], *, finish_reason: str = "stop") -> httpx.Response:
    lines: list[str] = []
    for idx, piece in enumerate(chunks):
        delta: dict[str, object] = {"content": piece}
        if idx == 0:
            delta["role"] = "assistant"
        pkt = {
            "id": "cmpl-sse-think",
            "object": "chat.completion.chunk",
            "created": 1700000200,
            "model": "qwen3-reasoning",
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        }
        lines.append(f"data: {json.dumps(pkt, ensure_ascii=False)}\n\n")
    end_pkt = {
        "id": "cmpl-sse-think",
        "object": "chat.completion.chunk",
        "created": 1700000200,
        "model": "qwen3-reasoning",
        "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
    }
    lines.append(f"data: {json.dumps(end_pkt)}\n\ndata: [DONE]\n\n")
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        content="".join(lines).encode("utf-8"),
    )


def _collect_sse_events(raw_sse: str) -> tuple[list[str], dict[str, object]]:
    tokens: list[str] = []
    done_payload: dict[str, object] = {}
    for block in raw_sse.split("\n\n"):
        if block.startswith("event: token"):
            for ln in block.splitlines():
                if ln.startswith("data:"):
                    tokens.append(str(json.loads(ln[5:].strip())["text"]))
        elif block.startswith("event: done"):
            for ln in block.splitlines():
                if ln.startswith("data:"):
                    done_payload = json.loads(ln[5:].strip())
    return tokens, done_payload


def test_sse_stream_withholds_fragmented_think_tokens_and_streams_clean_answer(
    tmp_path: Path,
) -> None:
    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    payroll_doc = uploads / "payroll.md"
    payroll_doc.write_text(
        "# Bảng lương\nMức phụ cấp của mã NV_8899 là 42 triệu đồng.",
        encoding="utf-8",
    )

    def _stream_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        msgs = body["messages"]
        user_msgs = [str(m.get("content", "")) for m in msgs if m["role"] == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""

        if "CẮT_CỤT_SSE" in latest_user:
            if stream:
                return _sse_chat_response(
                    ["<THINK>", "Unfinished English thought 444333 before cutoff"],
                    finish_reason="length",
                )
            return _json_chat_response("<THINK>Unfinished English thought 444333")

        if "NV_8899" in latest_user:
            chunks = [
                "<Think>English ",
                "draft 999,999 USD</Think>\n\n",
                "Phụ cấp của mã NV_8899 ",
                "là 42 triệu đồng [payroll.md#bảng-lương].",
            ]
            return _sse_chat_response(chunks) if stream else _json_chat_response("".join(chunks))

        chunks = [
            "  ",
            "<th",
            "ink>Draft ",
            "1 < 2 in English 555666</th",
            "ink>",
            "<THINK>Second ",
            "draft</THINK",
            ">\n\n",
            "Xin chào! ",
            "Tỷ lệ 2 < 5 ",
            "hoạt động bình thường.",
        ]
        return _sse_chat_response(chunks) if stream else _json_chat_response("".join(chunks))

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_stream_handler)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="qwen3-reasoning", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_s2"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_const_embed,
    )

    with TestClient(app) as client:
        assert client.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(payroll_doc), "visibility": "private"},
        ).status_code == 200

        # 1. Real-time unbuffered SSE turn with fragmented <think> tags & math '<' operator
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Chào buổi sáng!", "session_id": "s2_stream"},
        ) as resp1:
            assert resp1.status_code == 200
            tokens1, done1 = _collect_sse_events("".join(resp1.iter_text()))

        assert len(tokens1) >= 2
        for tok in tokens1:
            assert "<think" not in tok.lower()
            assert "</think" not in tok.lower()
            assert "555666" not in tok
            assert "Draft" not in tok
        assert "".join(tokens1) == "Xin chào! Tỷ lệ 2 < 5 hoạt động bình thường."
        assert done1["status"] == "completed"

        # 2. Grounded Knowledge Document SSE turn preserves valid Vietnamese reply & citations
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Mức phụ cấp của mã NV_8899 là bao nhiêu?", "session_id": "s2_stream"},
        ) as resp2:
            assert resp2.status_code == 200
            tokens2, done2 = _collect_sse_events("".join(resp2.iter_text()))

        joined2 = "".join(tokens2)
        assert joined2 == "Phụ cấp của mã NV_8899 là 42 triệu đồng [payroll.md#bảng-lương]."
        assert "999,999" not in joined2
        assert any(c["source"] == "payroll.md" for c in done2["citations"])  # type: ignore[index]

        # 3. Truncated unclosed <think> on SSE never leaks draft tokens and emits clean fallback
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Chào bạn CẮT_CỤT_SSE!", "session_id": "s2_stream"},
        ) as resp3:
            assert resp3.status_code == 200
            tokens3, done3 = _collect_sse_events("".join(resp3.iter_text()))

        joined3 = "".join(tokens3)
        assert joined3.strip() != ""
        assert "<think" not in joined3.lower()
        assert "444333" not in joined3
        assert "Unfinished" not in joined3
        assert done3["status"] == "completed"

        # 4. Persisted Session state from SSE turns contains zero <think> drafts
        sess = client.get("/api/v1/sessions/s2_stream").json()
        for msg in sess["messages"]:
            assert "<think" not in msg["text"].lower()
            assert "555666" not in msg["text"]
            assert "999,999" not in msg["text"]
            assert "444333" not in msg["text"]


def test_plan_workflow_and_multi_query_rag_ignore_braces_and_brackets_inside_think(
    tmp_path: Path,
) -> None:
    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    runbook = uploads / "ops-runbook.md"
    runbook.write_text(
        "# Sổ tay vận hành\nQuy trình chuẩn cho mã ERR_PLAN_77 là khởi động lại bộ đồng bộ.",
        encoding="utf-8",
    )

    embedded_inputs: list[str] = []

    async def _recording_embed(texts: list[str]) -> list[list[float]]:
        embedded_inputs.extend(texts)
        out: list[list[float]] = []
        for txt in texts:
            if "ERR_PLAN_77" in txt:
                out.append([1.0, 0.0, 0.0])
            else:
                out.append([0.0, 1.0, 0.0])
        return out

    def _workflow_and_rag_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        msgs = body["messages"]
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m["role"] == "system")
        all_user_txt = "\n".join(str(m.get("content", "")) for m in msgs if m["role"] == "user")

        # 1. Slot 2 RAGQueryPlanner (llm_multi_query)
        if "Break the user's complex question" in sys_txt:
            raw_plan_queries = (
                '<think>Draft array ["NOISE_DRAFT_QUERY_000", "bad_draft"] — wait, use ERR_PLAN_77.</think>\n'
                '["quy trình xử lý ERR_PLAN_77", "khởi động lại bộ đồng bộ"]'
            )
            return _json_chat_response(raw_plan_queries)

        # 2. Multi-step PlannerAgent
        if "PlannerAgent" in sys_txt:
            planner_out = (
                '<think>Drafting JSON {"goal": "WRONG_GOAL", "steps": [{"step_id": 1, "action": "WRONG_DRAFT_STEP_911"}]} '
                "and comparing {opt_a} vs {opt_b}.</think>\n"
                "Kế hoạch {đã duyệt}:\n"
                '{"goal": "Kiểm tra quy trình sự cố", "steps": ['
                '{"step_id": 1, "action": "Đối chiếu mã ERR_PLAN_77"}, '
                '{"step_id": 2, "action": "Tổng hợp hướng dẫn vận hành"}'
                "]}\n"
                "Ghi chú {hết}."
            )
            return _sse_chat_response([planner_out]) if stream else _json_chat_response(planner_out)

        # 3. Multi-step ExecutorAgent: verify clean parsed steps arrived without <think> or greedy-brace corruption
        if "thực thi đầy đủ từng bước trong kế hoạch được giao" in sys_txt:
            plan_ok = (
                "Mục tiêu: Kiểm tra quy trình sự cố" in all_user_txt
                and "1. Đối chiếu mã ERR_PLAN_77" in all_user_txt
                and "2. Tổng hợp hướng dẫn vận hành" in all_user_txt
                and "WRONG_DRAFT_STEP_911" not in all_user_txt
                and "{đã duyệt}" not in all_user_txt
            )
            verdict = "EXEC_PLAN_CLEAN_OK" if plan_ok else f"EXEC_PLAN_CORRUPTED:{all_user_txt}"
            exec_out = f"<think>Executor internal check...</think>\nKết quả thực thi: {verdict}."
            return _sse_chat_response([exec_out]) if stream else _json_chat_response(exec_out)

        # 4. Multi-step ReviewerAgent
        if "ReviewerAgent" in sys_txt:
            convo_blob = "\n".join(str(m.get("content", "")) for m in msgs)
            if "EXEC_PLAN_CLEAN_OK" in convo_blob and "<think" not in convo_blob.lower():
                rev_chunks = [
                    "<th",
                    "ink>Reviewer verifying steps in English {ok: true}...</th",
                    "ink>\n\n",
                    "Báo cáo hoàn tất: ",
                    "quy trình ERR_PLAN_77 đã được xác nhận sạch sẽ.",
                ]
            else:
                rev_chunks = [f"Báo cáo lỗi kế hoạch: {convo_blob}"]
            return (
                _sse_chat_response(rev_chunks)
                if stream
                else _json_chat_response("".join(rev_chunks))
            )

        return _json_chat_response("<think>idle</think>OK")

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
        RAG_QUERY_PLANNER="llm_multi_query",
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_workflow_and_rag_handler)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="qwen3-reasoning", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_s3"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_recording_embed,
    )

    with TestClient(app) as client:
        assert client.post(
            "/api/v1/knowledge/ingest",
            json={"path": str(runbook), "visibility": "public"},
        ).status_code == 200
        embedded_inputs.clear()

        # A. Multi-query RAG planner strips <think>[...]</think> before parsing JSON sub-query array
        r_search = client.post(
            "/api/v1/knowledge/search",
            json={
                "query": "Làm thế nào khắc phục sự cố hệ thống đồng bộ đang treo?",
                "top_k": 4,
            },
        )
        assert r_search.status_code == 200
        hits = r_search.json()["hits"]
        assert len(hits) >= 1
        assert hits[0]["source"] == "ops-runbook.md"
        assert all("NOISE_DRAFT_QUERY_000" not in item for item in embedded_inputs)
        assert any("ERR_PLAN_77" in item for item in embedded_inputs)

        # B. Sync multi-step plan workflow (POST /api/v1/chat, mode='plan')
        r_plan_sync = client.post(
            "/api/v1/chat",
            json={
                "message": "Lập kế hoạch kiểm tra quy trình sự cố",
                "session_id": "s3_plan",
                "mode": "plan",
            },
        )
        assert r_plan_sync.status_code == 200
        assert (
            r_plan_sync.json()["reply"]
            == "Báo cáo hoàn tất: quy trình ERR_PLAN_77 đã được xác nhận sạch sẽ."
        )

        # C. Streaming multi-step plan workflow (POST /api/v1/chat/stream, mode='plan')
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={
                "message": "Lập kế hoạch kiểm tra quy trình sự cố qua SSE",
                "session_id": "s3_plan",
                "mode": "plan",
            },
        ) as sse_plan:
            assert sse_plan.status_code == 200
            plan_tokens, plan_done = _collect_sse_events("".join(sse_plan.iter_text()))

        for tok in plan_tokens:
            assert "<think" not in tok.lower()
            assert "Reviewer verifying" not in tok
        assert (
            "".join(plan_tokens)
            == "Báo cáo hoàn tất: quy trình ERR_PLAN_77 đã được xác nhận sạch sẽ."
        )
        assert plan_done["execution_mode"] == "workflow_plan"

        # D. Session history for plan turns contains zero <think> drafts
        sess = client.get("/api/v1/sessions/s3_plan").json()
        assert sess["turn_count"] == 2
        for msg in sess["messages"]:
            assert "<think" not in msg["text"].lower()
            assert "WRONG_DRAFT_STEP_911" not in msg["text"]


def test_rolling_session_summarization_and_post_approval_persist_zero_think_drafts(
    tmp_path: Path,
) -> None:
    clear_grounded_answer_cache()
    observed_prompts: list[list[dict[str, object]]] = []

    def _summary_and_approval_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        msgs = body["messages"]
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m["role"] == "system")
        last_txt = str(msgs[-1].get("content", ""))

        # Rolling ContextSummarizer
        if "gạch đầu dòng súc tích" in sys_txt:
            return _json_chat_response(
                "<think>Internal summarizer scratchpad SUMMARIZER_DRAFT_LEAK_771 in English...</think>\n"
                "- Người dùng đang triển khai nâng cấp mô hình ngôn ngữ cục bộ không gián đoạn."
            )

        observed_prompts.append(msgs)

        # High-risk tool call triggering pending_approval
        if "Xóa tệp nháp temp.md" in last_txt or "en_temp.md" in last_txt:
            target_file = "en_temp.md" if "en_temp.md" in last_txt else "temp.md"
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-del-think",
                    "object": "chat.completion",
                    "created": 1700000500,
                    "model": "qwen3-reasoning",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": "<think>Calling delete_sandbox_file...</think>",
                                "tool_calls": [
                                    {
                                        "id": "tc_del_1",
                                        "type": "function",
                                        "function": {
                                            "name": "delete_sandbox_file",
                                            "arguments": json.dumps({"path": target_file}),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )

        if "Keep it for review" in last_txt:
            return _json_chat_response("<think>Truncated post-approval reasoning before closing tag")

        if "đã bị TỪ CHỐI" in last_txt:
            return _json_chat_response(
                "<think>Approval rejected draft APPROVAL_DRAFT_882...</think>\n"
                "Đã giữ nguyên tệp temp.md theo quyết định từ chối của bạn."
            )

        return _json_chat_response(
            "<think>Turn scratchpad TURN_DRAFT_663...</think>\n"
            + ("Phản hồi kiến trúc hệ thống AI cục bộ chi tiết. " * 25)
        )

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        MAX_HISTORY_APPROX_TOKENS=500,
        TARGET_POST_COMPACT_TOKENS=250,
        MAX_HISTORY_MESSAGES=4,
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(_summary_and_approval_handler)
        ),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="qwen3-reasoning", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_s4"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_const_embed,
    )

    with TestClient(app) as client:
        for turn in range(1, 5):
            r = client.post(
                "/api/v1/chat",
                json={
                    "message": f"Lượt {turn}: " + ("Thiết kế bộ lọc suy luận cho trợ lý cục bộ. " * 12),
                    "session_id": "s4_rolling",
                },
            )
            assert r.status_code == 200
            assert "<think" not in r.json()["reply"].lower()
            assert "TURN_DRAFT_663" not in r.json()["reply"]

        # Trigger HIGH-risk tool pause & reject approval
        r_pause = client.post(
            "/api/v1/chat",
            json={"message": "Xóa tệp nháp temp.md", "session_id": "s4_rolling"},
        )
        assert r_pause.status_code == 202
        approval_id = r_pause.json()["approval_request"]["approval_id"]

        r_decide = client.post(
            f"/api/v1/approvals/{approval_id}/decide",
            json={"decision": "reject", "reason": "Giữ lại để đối chiếu"},
        )
        assert r_decide.status_code == 200
        assert (
            r_decide.json()["reply"]
            == "Đã giữ nguyên tệp temp.md theo quyết định từ chối của bạn."
        )
        assert "APPROVAL_DRAFT_882" not in r_decide.json()["reply"]

        # English session post-approval truncated <think> uses English fallback (not hardcoded Vietnamese)
        r_en_pause = client.post(
            "/api/v1/chat",
            json={"message": "Please delete sandbox file en_temp.md", "session_id": "s4_en_appr"},
        )
        assert r_en_pause.status_code == 202
        en_appr_id = r_en_pause.json()["approval_request"]["approval_id"]
        r_en_decide = client.post(
            f"/api/v1/approvals/{en_appr_id}/decide",
            json={"decision": "reject", "reason": "Keep it for review"},
        )
        assert r_en_decide.status_code == 200
        assert "The model reached its output limit" in r_en_decide.json()["reply"]

        # Verify persisted Session summary & messages are 100% free of <think> drafts
        detail = client.get("/api/v1/sessions/s4_rolling").json()
        assert "nâng cấp mô hình ngôn ngữ cục bộ" in detail["summary"]
        assert "<think" not in detail["summary"].lower()
        assert "SUMMARIZER_DRAFT_LEAK_771" not in detail["summary"]
        for msg in detail["messages"]:
            assert "<think" not in msg["text"].lower()
            assert "TURN_DRAFT_663" not in msg["text"]
            assert "APPROVAL_DRAFT_882" not in msg["text"]

        # Verify injected rolling summary system prompt sent to model also has zero <think>
        summary_sys_msgs = [
            str(m.get("content", ""))
            for prompt in observed_prompts
            for m in prompt
            if m.get("role") == "system" and "[Tóm tắt hội thoại trước đó]" in str(m.get("content", ""))
        ]
        assert len(summary_sys_msgs) >= 1
        for sm in summary_sys_msgs:
            assert "<think" not in sm.lower()
            assert "SUMMARIZER_DRAFT_LEAK_771" not in sm




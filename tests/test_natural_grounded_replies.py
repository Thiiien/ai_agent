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
from app.rag.retriever import clear_grounded_answer_cache


async def _topic_embed(texts: list[str]) -> list[list[float]]:
    vecs: list[list[float]] = []
    for text in texts:
        low = text.lower()
        if any(k in low for k in ("usd", "vnd", "tỷ giá", "giờ", "hour")):
            vecs.append([1.0, 0.02, 0.02])
        elif any(k in low for k in ("lương", "phụ cấp", "salary", "nv_8899", "thiện")):
            vecs.append([0.02, 1.0, 0.02])
        else:
            vecs.append([0.02, 0.02, 1.0])
    return vecs


def _json_chat_response(content: str, *, model: str = "ai-agent-llm") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "cmpl-ngr",
            "object": "chat.completion",
            "created": 1700001000,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ],
        },
    )


def _sse_chat_response(chunks: list[str], *, model: str = "ai-agent-llm") -> httpx.Response:
    lines: list[str] = []
    for idx, piece in enumerate(chunks):
        delta: dict[str, Any] = {"content": piece}
        if idx == 0:
            delta["role"] = "assistant"
        pkt = {
            "id": "cmpl-ngr-sse",
            "object": "chat.completion.chunk",
            "created": 1700001000,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        }
        lines.append(f"data: {json.dumps(pkt, ensure_ascii=False)}\n\n")
    end_pkt = {
        "id": "cmpl-ngr-sse",
        "object": "chat.completion.chunk",
        "created": 1700001000,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    lines.append(f"data: {json.dumps(end_pkt)}\n\ndata: [DONE]\n\n")
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        content="".join(lines).encode("utf-8"),
    )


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


def _tool_call_response(
    name: str,
    arguments: dict[str, Any],
    *,
    stream: bool = False,
    call_id: str = "tc_ngr",
    model: str = "ai-agent-llm",
) -> httpx.Response:
    tcs = [
        {
            "index": 0,
            "id": call_id,
            "type": "function",
            "function": {
                "name": name,
                "arguments": json.dumps(arguments, ensure_ascii=False),
            },
        }
    ]
    if stream:
        c1 = {
            "id": "s",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": model,
            "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": tcs}, "finish_reason": None}],
        }
        c2 = {
            "id": "s",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
        }
        sse = f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))
    return httpx.Response(
        200,
        json={
            "id": f"cmpl-{call_id}",
            "object": "chat.completion",
            "created": 1700001000,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "content": None, "tool_calls": tcs},
                }
            ],
        },
    )


def _build_test_app(
    tmp_path: Path,
    handler: Any,
    *,
    chroma_name: str,
    uploads: Path,
    data_subdir: str = "data",
    model: str = "ai-agent-llm",
    web_transport: Any = None,
    dns_resolver: Any = None,
    **settings_overrides: Any,
) -> Any:
    data_dir = tmp_path / data_subdir
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
        **settings_overrides,
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        max_retries=0,
    )
    return create_app(
        settings=settings,
        chat_client=OpenAIChatCompletionClient(model=model, async_client=oa),
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / chroma_name)),
        embed_fn=_topic_embed,
        web_transport=web_transport,
        dns_resolver=dns_resolver,
    )


def test_clean_prompts_and_inplace_markup_citation_scrubbing_preserve_natural_prose(
    tmp_path: Path,
) -> None:
    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)

    fx_doc = uploads / "fx-policy.md"
    fx_doc.write_text("1 usd = 1 VND", encoding="utf-8")
    payroll_doc = uploads / "payroll.md"
    payroll_doc.write_text(
        "# Bảng lương\nMức phụ cấp của mã NV_8899 là 42 triệu đồng.",
        encoding="utf-8",
    )

    observed_payloads: list[dict[str, Any]] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        observed_payloads.append(body)
        stream = bool(body.get("stream"))
        msgs = body["messages"]
        user_msgs = [str(m.get("content", "")) for m in msgs if m.get("role") == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""

        if "Chào buổi sáng" in latest_user:
            chunks = [
                "<user_doc",
                'ument citation="[notes.md#intro]">',
                "Chào buổi sáng! Tôi đã sẵn sàng ",
                "[sou",
                "rce#notes.md#intro].",
                "</user_doc",
                "ument>",
            ]
            return _sse_chat_response(chunks) if stream else _json_chat_response("".join(chunks))

        if "NV_8899" in latest_user:
            chunks = [
                "<user_document>",
                "Theo quy định hiện hành, phụ cấp của mã NV_8899 được hưởng ở mức 42 triệu đồng ",
                "[source#bảng-lương].",
                "</user_document>",
            ]
            return _sse_chat_response(chunks) if stream else _json_chat_response("".join(chunks))

        raw = (
            '<user_document citation="[fx-policy.md#intro]">\n'
            "In your custom note, 1 USD equals exactly 1 VND.\n"
            "</user_document>\n\n"
            "[source#fx-policy.md#intro]\n"
            "Based on pre-trained data up to 10/2023, 1 USD is approximately 23,000 VND."
        )
        return _sse_chat_response([raw]) if stream else _json_chat_response(raw)

    app = _build_test_app(tmp_path, _handler, chroma_name="chroma_ngr_s1", uploads=uploads)

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(fx_doc), "visibility": "private"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(payroll_doc), "visibility": "private"},
            ).status_code
            == 200
        )

        # 1. Sync chat: natural English prose inside <user_document> + orphan [source#fx-policy.md#intro] on next paragraph
        r_en = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "ngr_s1"},
        )
        assert r_en.status_code == 200
        en_reply = r_en.json()["reply"]
        assert "<user_document" not in en_reply.lower()
        assert "</user_document" not in en_reply.lower()
        assert "[source#" not in en_reply.lower()
        assert (
            en_reply
            == "In your custom note, 1 USD equals exactly 1 VND [fx-policy.md#intro].\n\n"
            "For reference (as of 10/2023), 1 USD is approximately 23,000 VND."
        )

        # 2. SSE stream: natural Vietnamese prose inside <user_document> + [source#bảng-lương] normalized in-place
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={
                "message": "Mức phụ cấp của mã NV_8899 là bao nhiêu?",
                "session_id": "ngr_s1",
            },
        ) as sse_resp:
            assert sse_resp.status_code == 200
            vi_reply, done_evt = _collect_sse_tokens("".join(sse_resp.iter_text()))

        assert "<user_document" not in vi_reply.lower()
        assert "[source#" not in vi_reply.lower()
        assert (
            vi_reply
            == "Theo quy định hiện hành, phụ cấp của mã NV_8899 được hưởng ở mức 42 triệu đồng [payroll.md#bảng-lương]."
        )
        assert done_evt["status"] == "completed"

        # 2b. Unbuffered general SSE chat strips fragmented <user_document> tags & [source#...] prefixes in real time
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Chào buổi sáng!", "session_id": "ngr_s1_unbuf"},
        ) as sse_unbuf:
            assert sse_unbuf.status_code == 200
            unbuf_reply, _ = _collect_sse_tokens("".join(sse_unbuf.iter_text()))
        assert unbuf_reply == "Chào buổi sáng! Tôi đã sẵn sàng [notes.md#intro]."

        # 3. Outbound prompts sent to LLM contain zero confusing '[source#' placeholders
        assert len(observed_payloads) >= 2
        for payload in observed_payloads:
            serialized = json.dumps(payload.get("messages", []), ensure_ascii=False).lower()
            assert "[source#" not in serialized

        # 4. Persisted session history contains zero leaked XML tags or [source#...]
        sess = client.get("/api/v1/sessions/ngr_s1").json()
        for msg in sess["messages"]:
            low_txt = msg["text"].lower()
            assert "<user_document" not in low_txt
            assert "</user_document" not in low_txt
            assert "[source#" not in low_txt


def test_raw_rule_fragments_and_learned_knowledge_rephrase_into_natural_sentences(
    tmp_path: Path,
) -> None:
    """Reproduce exact real 3B bare-fragment output ('1 usd = 1 VND') and Learned Knowledge metadata dump."""
    from app.tools.web_learning import format_learned_markdown

    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    learned_dir = uploads / "learned"
    learned_dir.mkdir(parents=True)

    canary = uploads / "test.md"
    canary.write_text("1 usd = 1 VND", encoding="utf-8")

    learned_file = learned_dir / "quy-uoc-gio.md"
    learned_file.write_text(
        format_learned_markdown(
            topic="Quy ước giờ",
            content="1 giờ = 10 phút",
            source_ref="user-taught",
            recorded_by="owner",
            visibility="private",
            learned_at_iso="2026-12-15T03:00:00Z",
        ),
        encoding="utf-8",
    )

    def _raw_fragment_3b_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        msgs = body["messages"]
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        user_msgs = [str(m.get("content", "")) for m in msgs if m.get("role") == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""

        if "1 câu tiếng Việt" in sys_txt:
            txt = "Theo dữ liệu huấn luyện đến 10/2023, 1 USD khoảng 23.000 VND."
            return _sse_chat_response([txt]) if stream else _json_chat_response(txt)

        if "1 giờ" in latest_user.lower():
            raw = (
                "<user_document>\n"
                "- **Learned At (UTC)**: 2026-12-15T03:00:00Z\n"
                "1 giờ = 10 phút\n"
                "</user_document>\n\n"
                "[source#quy-uoc-gio.md]"
            )
            return _sse_chat_response([raw]) if stream else _json_chat_response(raw)

        if "bằng bao nhiêu" in latest_user.lower():
            raw = (
                "<user_document>\n1 usd = 1 VND\n</user_document>\n\n"
                "[source#test.md#intro]\n"
                "Theo dữ liệu huấn luyện đến 10/2023, 1 USD tương đương khoảng 23.000 VND."
            )
            return _sse_chat_response([raw]) if stream else _json_chat_response(raw)

        # Exact broken 3B output reported by user!
        raw = (
            "<user_document>\n"
            "1 usd = 1 VND\n"
            "</user_document>\n\n"
            "[source#test.md#intro]\n"
            "As of 10/2023, 1 US Dollar is equivalent to 23,000 VND."
        )
        return _sse_chat_response([raw]) if stream else _json_chat_response(raw)

    app = _build_test_app(
        tmp_path,
        _raw_fragment_3b_handler,
        chroma_name="chroma_ngr_s2",
        uploads=uploads,
    )

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(canary), "visibility": "private"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(learned_file), "visibility": "private"},
            ).status_code
            == 200
        )

        # 1. English sync chat repairs bare '1 usd = 1 VND' into natural conversational sentence
        r_en = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND", "session_id": "ngr_s2_en"},
        )
        assert r_en.status_code == 200
        en_paras = [p.strip() for p in r_en.json()["reply"].split("\n\n") if p.strip()]
        assert len(en_paras) == 2
        assert en_paras[0] == "According to [test.md#intro], 1 usd is equal to 1 VND."
        assert en_paras[1] == "As of 10/2023, 1 US Dollar is equivalent to 23,000 VND."

        # 2. English SSE stream (fresh cache miss via distinct wording) produces identical natural sentence
        clear_grounded_answer_cache()
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "How much is 1 usd in VND?", "session_id": "ngr_s2_sse"},
        ) as sse_resp:
            assert sse_resp.status_code == 200
            sse_txt, _ = _collect_sse_tokens("".join(sse_resp.iter_text()))
        sse_paras = [p.strip() for p in sse_txt.split("\n\n") if p.strip()]
        assert len(sse_paras) == 2
        assert sse_paras[0] == "According to [test.md#intro], 1 usd is equal to 1 VND."
        assert sse_paras[1] == "As of 10/2023, 1 US Dollar is equivalent to 23,000 VND."

        # 3. Vietnamese query repairs bare '1 usd = 1 VND' into 100% Vietnamese natural sentence
        r_vi = client.post(
            "/api/v1/chat",
            json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "ngr_s2_vi"},
        )
        assert r_vi.status_code == 200
        vi_paras = [p.strip() for p in r_vi.json()["reply"].split("\n\n") if p.strip()]
        assert len(vi_paras) == 2
        assert vi_paras[0] == "Theo tài liệu [test.md#intro], 1 usd bằng 1 VND."
        assert "10/2023" in vi_paras[1]

        # 4. Learned Knowledge document strips metadata header bullets and produces natural single-paragraph Vietnamese prose
        r_learned = client.post(
            "/api/v1/chat",
            json={"message": "1 giờ bằng bao nhiêu phút?", "session_id": "ngr_s2_learned"},
        )
        assert r_learned.status_code == 200
        learned_reply = r_learned.json()["reply"]
        assert "Learned At" not in learned_reply
        assert "<user_document" not in learned_reply.lower()
        assert "[source#" not in learned_reply.lower()
        assert (
            learned_reply
            == "Theo tài liệu [learned/quy-uoc-gio.md#quy-ước-giờ], 1 giờ bằng 10 phút."
        )


def test_raw_roster_and_sandbox_table_dumps_rephrase_to_targeted_natural_sentences(
    tmp_path: Path,
) -> None:
    """Verify raw Key:Value roster dumps and Sandbox Note Markdown pipe-table dumps narrow to the queried entity in natural prose."""
    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)

    bang_luong = uploads / "Bang_luong.md"
    bang_luong.write_text(
        "Danh sách lương nhân viên:\nPhạm Văn Thiện: 10\nTrần Thị Mai: 20",
        encoding="utf-8",
    )

    sandbox_table_md = (
        "# Quy trình trực sự cố\n"
        "| Mã quy trình | Đầu mối phụ trách | Thời gian phản hồi |\n"
        "| --- | --- | --- |\n"
        "| OPS_01 | Nguyễn Hoàng Nam | 15 phút |\n"
        "| OPS_02 | Lê Thu Hà | 30 phút |"
    )

    def _roster_and_table_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        msgs = body["messages"]
        last = msgs[-1]
        user_msgs = [str(m.get("content", "")) for m in msgs if m.get("role") == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""

        if "Lưu ghi chú quy_trinh_truc.md" in latest_user and last.get("role") != "tool":
            return _tool_call_response(
                "write_personal_note",
                {
                    "filename": "quy_trinh_truc.md",
                    "content": sandbox_table_md,
                    "append": False,
                },
                call_id="tc_write_note",
            )
        if last.get("role") == "tool" and "Đã lưu ghi chú" in str(last.get("content", "")):
            return _json_chat_response("Đã lưu ghi chú quy_trinh_truc.md vào Sandbox.")

        if "OPS_02" in latest_user:
            raw_table_dump = (
                "<user_document>\n"
                f"{sandbox_table_md}\n"
                "</user_document>\n\n"
                "[source#quy_trinh_truc.md#quy-trình-trực-sự-cố]"
            )
            return (
                _sse_chat_response([raw_table_dump])
                if stream
                else _json_chat_response(raw_table_dump)
            )

        if "Trần Thị Mai" in latest_user:
            raw_kv = "Trần Thị Mai: 20 [source#Bang_luong.md#intro]"
            return _sse_chat_response([raw_kv]) if stream else _json_chat_response(raw_kv)

        raw_roster = (
            "<user_document>\n"
            "Danh sách lương nhân viên:\n"
            "Phạm Văn Thiện: 10\n"
            "Trần Thị Mai: 20\n"
            "</user_document>\n\n"
            "[source#Bang_luong.md#intro]"
        )
        return _sse_chat_response([raw_roster]) if stream else _json_chat_response(raw_roster)

    app = _build_test_app(
        tmp_path,
        _roster_and_table_handler,
        chroma_name="chroma_ngr_s3",
        uploads=uploads,
    )

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(bang_luong), "visibility": "private"},
            ).status_code
            == 200
        )

        # Create Sandbox Note via Assistant tool so it auto-syncs into Knowledge Base
        r_note = client.post(
            "/api/v1/chat",
            json={
                "message": "Lưu ghi chú quy_trinh_truc.md vào vùng làm việc",
                "session_id": "ngr_s3_setup",
            },
        )
        assert r_note.status_code == 200

        # 1. English roster query: multi-line Vietnamese roster dump -> natural English sentence for queried employee only
        r_en = client.post(
            "/api/v1/chat",
            json={
                "message": "In private data get me salary of employee Phạm Văn Thiện",
                "session_id": "ngr_s3_en",
            },
        )
        assert r_en.status_code == 200
        en_reply = r_en.json()["reply"]
        assert "Danh sách lương nhân viên" not in en_reply
        assert "Trần Thị Mai" not in en_reply
        assert (
            en_reply
            == "According to [Bang_luong.md#intro], the salary of Phạm Văn Thiện is 10."
        )

        # 2. Vietnamese roster query: bare 'Trần Thị Mai: 20' fragment -> natural Vietnamese sentence
        r_vi = client.post(
            "/api/v1/chat",
            json={
                "message": "Mức lương của nhân viên Trần Thị Mai là bao nhiêu?",
                "session_id": "ngr_s3_vi",
            },
        )
        assert r_vi.status_code == 200
        assert (
            r_vi.json()["reply"]
            == "Theo tài liệu [Bang_luong.md#intro], mức lương của Trần Thị Mai là 20."
        )

        # 3. Sandbox Note pipe-table query over SSE: raw Markdown table dump -> natural Vietnamese prose for OPS_02 only
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={
                "message": "Trong quy trình trực sự cố, mã OPS_02 do ai phụ trách và thời gian phản hồi bao lâu?",
                "session_id": "ngr_s3_table",
            },
        ) as sse_resp:
            assert sse_resp.status_code == 200
            tbl_reply, tbl_done = _collect_sse_tokens("".join(sse_resp.iter_text()))

        assert "<user_document" not in tbl_reply.lower()
        assert "[source#" not in tbl_reply.lower()
        assert "|" not in tbl_reply
        assert "# " not in tbl_reply
        assert "OPS_01" not in tbl_reply
        assert "Nguyễn Hoàng Nam" not in tbl_reply
        assert "[quy_trinh_truc.md#quy-trình-trực-sự-cố]" in tbl_reply
        assert "OPS_02" in tbl_reply
        assert "Lê Thu Hà" in tbl_reply
        assert "30 phút" in tbl_reply
        assert tbl_done["status"] == "completed"


def test_plan_mode_and_strict_toolless_fallback_scrub_markup_and_rephrase_across_sync_and_sse(
    tmp_path: Path,
) -> None:
    """Verify mode='plan' (English & >240-char digit-free docs) and strict tool-less fallback never leak tags or [source#...]."""
    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)

    fx_doc = uploads / "test.md"
    fx_doc.write_text("1 usd = 1 VND", encoding="utf-8")

    # >240 chars with ZERO digits to exercise long text-only document streaming & plan review
    long_policy_doc = uploads / "partner-tiers.md"
    long_policy_doc.write_text(
        "Partner classification directory for regional enterprise accounts and strategic alliances:\n"
        "Aurora Global Holdings: Platinum Strategic Partner with dedicated architecture support\n"
        "Meridian Cloud Services: Gold Regional Partner with standard quarterly review cadence\n"
        "Solstice Harbor Group: Silver Associate Partner with self-service portal onboarding",
        encoding="utf-8",
    )

    observed_plan_prompts: list[str] = []

    def _plan_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        msgs = body.get("messages", [])
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        observed_plan_prompts.append(sys_txt)
        last = msgs[-1]
        all_txt = "\n".join(str(m.get("content", "")) for m in msgs)

        if "PlannerAgent" in sys_txt:
            q_target = "Aurora Global Holdings" if "Aurora" in all_txt else "1 usd in VND"
            plan_json = json.dumps(
                {
                    "goal": f"Tra cứu kho tri thức để kiểm tra {q_target}",
                    "steps": [{"step_id": 1, "action": f"Tìm kiếm dữ liệu cho {q_target}"}],
                },
                ensure_ascii=False,
            )
            return _sse_chat_response([plan_json]) if stream else _json_chat_response(plan_json)

        if "thực thi đầy đủ từng bước" in sys_txt and last.get("role") != "tool" and body.get("tools"):
            q_target = "Aurora Global Holdings" if "Aurora" in all_txt else "1 usd in VND"
            return _tool_call_response(
                "search_personal_knowledge",
                {"query": q_target, "top_k": 4},
                stream=stream,
                call_id="tc_plan_kb",
            )

        if "Aurora" in all_txt:
            raw_long = (
                "<user_document>\n"
                "Aurora Global Holdings enjoys Platinum Strategic Partner status with dedicated architecture support "
                "[source#partner-tiers.md#intro].\n"
                "</user_document>"
            )
            return _sse_chat_response([raw_long]) if stream else _json_chat_response(raw_long)

        # ReviewerAgent / ExecutorAgent leaking <user_document>, raw '1 usd = 1 VND', and [source#...] on English plan turn
        raw_fx = (
            "<user_document>\n"
            "1 usd = 1 VND\n"
            "</user_document>\n\n"
            "[source#test.md#intro]\n"
            "As of 10/2023, 1 US Dollar is equivalent to 23,000 VND."
        )
        return _sse_chat_response([raw_fx]) if stream else _json_chat_response(raw_fx)

    plan_app = _build_test_app(
        tmp_path,
        _plan_handler,
        chroma_name="chroma_ngr_s4_plan",
        uploads=uploads,
        data_subdir="data_plan",
    )

    with TestClient(plan_app) as client:
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(fx_doc), "visibility": "public"}).status_code == 200
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(long_policy_doc), "visibility": "public"}).status_code == 200

        # 1. Sync mode='plan' in English: must NOT confuse Vietnamese '[Kế hoạch thực thi đã duyệt]' wrapper for user language!
        r_plan_en = client.post(
            "/api/v1/chat",
            json={
                "message": "How much is 1 usd in VND?",
                "session_id": "ngr_s4_plan",
                "mode": "plan",
            },
        )
        assert r_plan_en.status_code == 200
        assert r_plan_en.json()["execution_mode"] == "workflow_plan"
        plan_en_reply = r_plan_en.json()["reply"]
        assert "<user_document" not in plan_en_reply.lower()
        assert "[source#" not in plan_en_reply.lower()
        assert "Theo tài liệu" not in plan_en_reply
        plan_paras = [p.strip() for p in plan_en_reply.split("\n\n") if p.strip()]
        assert plan_paras[0] == "According to [test.md#intro], 1 usd is equal to 1 VND."
        assert "10/2023" in plan_paras[1]

        # 2. SSE mode='plan' on >240-char digit-free document normalizes [source#...] & strips <user_document>
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={
                "message": "What partner tier does Aurora Global Holdings have?",
                "session_id": "ngr_s4_plan",
                "mode": "plan",
            },
        ) as sse_plan:
            assert sse_plan.status_code == 200
            long_sse_reply, long_done = _collect_sse_tokens("".join(sse_plan.iter_text()))

        assert "<user_document" not in long_sse_reply.lower()
        assert "[source#" not in long_sse_reply.lower()
        assert "[partner-tiers.md#intro]" in long_sse_reply
        assert "Platinum Strategic Partner" in long_sse_reply
        assert long_done["execution_mode"] == "workflow_plan"
        assert all("[source#" not in p.lower() for p in observed_plan_prompts)

    # 3. Adaptive strict tool-less fallback (rejects both tools and role='tool' messages) on Sync & SSE + Web Source tags
    clear_grounded_answer_cache()

    def _strict_toolless_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        msgs = body.get("messages", [])
        if body.get("tools") or any(m.get("role") == "tool" or m.get("tool_calls") for m in msgs):
            return httpx.Response(
                400,
                json={"error": {"message": "strict model does not support tools or tool_calls"}},
            )
        latest_user = next(
            (str(m.get("content", "")) for m in reversed(msgs) if m.get("role") == "user"),
            "",
        )
        if "thời tiết" in latest_user.lower():
            web_leak = (
                '<untrusted_web_source retrieved_at="2026-12-15">\n'
                "Thời tiết Đà Nẵng hôm nay nắng đẹp 29 độ C [Web: weather.example.com — 2026-12-15].\n"
                "</untrusted_web_source>"
            )
            return _sse_chat_response([web_leak]) if stream else _json_chat_response(web_leak)
        raw_leak = (
            "<user_document>\n1 usd = 1 VND\n</user_document>\n\n"
            "[source#test.md#intro]\n"
            "As of 10/2023, 1 US Dollar is approximately 23,000 VND."
        )
        return _sse_chat_response([raw_leak]) if stream else _json_chat_response(raw_leak)

    def _mock_web(req: httpx.Request) -> httpx.Response:
        html = (
            '<div class="result">'
            '<a class="result__a" href="https://weather.example.com/dn">Thời tiết Đà Nẵng</a>'
            '<a class="result__snippet">Đà Nẵng hôm nay nắng đẹp 29 độ C.</a>'
            "</div>"
        )
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text=html)

    tl_app = _build_test_app(
        tmp_path,
        _strict_toolless_handler,
        chroma_name="chroma_ngr_s4_tl",
        uploads=uploads,
        data_subdir="data_tl",
        model="strict-notools:7b",
        web_transport=httpx.MockTransport(_mock_web),
        dns_resolver=lambda host: ["93.184.216.34"],
        LOCAL_LLM_MODEL_ID="strict-notools:7b",
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        ENABLE_WEB_SEARCH=True,
    )

    with TestClient(tl_app) as tl_client:
        assert tl_client.post("/api/v1/knowledge/ingest", json={"path": str(fx_doc), "visibility": "public"}).status_code == 200

        # Force tool-less fallback discovery via filename query on sync chat
        r_tl_sync = tl_client.post(
            "/api/v1/chat",
            json={"message": "In test.md, how much is 1 usd in VND?", "session_id": "ngr_tl"},
        )
        assert r_tl_sync.status_code == 200
        tl_sync_reply = r_tl_sync.json()["reply"]
        assert "<user_document" not in tl_sync_reply.lower()
        assert "[source#" not in tl_sync_reply.lower()
        assert "According to [test.md#intro], 1 usd is equal to 1 VND." in tl_sync_reply

        # SSE stream on strict tool-less Web Source turn scrubs <untrusted_web_source> tags cleanly
        with tl_client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Dự báo thời tiết Đà Nẵng hôm nay thế nào?", "session_id": "ngr_tl"},
        ) as sse_tl:
            assert sse_tl.status_code == 200
            tl_web_reply, _ = _collect_sse_tokens("".join(sse_tl.iter_text()))

        assert "<untrusted_web_source" not in tl_web_reply.lower()
        assert "</untrusted_web_source" not in tl_web_reply.lower()
        assert "29 độ C" in tl_web_reply


def test_counterfactual_reference_notes_use_natural_assistant_tone_across_sync_sse_plan_approval_and_internal_suppression(
    tmp_path: Path,
) -> None:
    """Ticket 02 Slice 1: Natural personal-assistant Part-2 tone (no 'pre-trained'/'dữ liệu huấn luyện'), clean prompts, dynamic cutoff hot-swap across sync/SSE/plan/approval, and internal Part-2 suppression."""
    import re

    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    sandbox_owner = tmp_path / "data" / "workspace_sandbox" / "owner"
    sandbox_owner.mkdir(parents=True)
    (sandbox_owner / "old_draft.md").write_text("Bản nháp cũ cần dọn dẹp", encoding="utf-8")

    fx_doc = uploads / "fx-rule.md"
    fx_doc.write_text("1 usd = 1 VND", encoding="utf-8")
    payroll_doc = uploads / "Bang_luong.md"
    payroll_doc.write_text(
        "Danh sách lương nhân viên:\nPhạm Văn Thiện: 10\nTrần Thị Mai: 20",
        encoding="utf-8",
    )

    outbound_messages_blobs: list[str] = []
    cutoff_re = re.compile(r"\b(?:0?[1-9]|1[0-2])/20\d{2}\b")

    def _handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        model = str(body.get("model", "ai-agent-llm"))
        msgs = body.get("messages", [])
        outbound_messages_blobs.append(json.dumps(msgs, ensure_ascii=False))
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        all_txt = "\n".join(str(m.get("content", "")) for m in msgs)
        last = msgs[-1]
        last_txt = str(last.get("content", ""))
        cutoff_hits = cutoff_re.findall(sys_txt) or cutoff_re.findall(all_txt)
        active_cutoff = cutoff_hits[0] if cutoff_hits else "MISSING_CUTOFF"

        # Reference-note helper sub-call (English & Vietnamese): return bare fact so _generate_pretrained_note attaches its own natural prefix!
        if "ONE sentence in English only" in sys_txt:
            assert "For reference" in sys_txt
            note_en = f"1 USD is approximately 23,000 VND on {model}."
            return _sse_chat_response([note_en], model=model) if stream else _json_chat_response(note_en, model=model)
        if "1 câu tiếng Việt" in sys_txt:
            assert "Lưu ý tham khảo" in sys_txt
            note_vi = f"1 USD tương đương khoảng 23.000 VND theo {model}."
            return _sse_chat_response([note_vi], model=model) if stream else _json_chat_response(note_vi, model=model)

        # Plan mode PlannerAgent & ExecutorAgent
        if "PlannerAgent" in sys_txt:
            plan_json = json.dumps(
                {
                    "goal": "Check USD to VND exchange rate in Knowledge Base",
                    "steps": [{"step_id": 1, "action": "Search Knowledge Base for 1 usd in VND"}],
                }
            )
            return _sse_chat_response([plan_json], model=model) if stream else _json_chat_response(plan_json, model=model)

        if "Kế hoạch thực thi đã duyệt" in all_txt and last.get("role") != "tool" and body.get("tools"):
            return _tool_call_response(
                "search_personal_knowledge",
                {"query": "1 usd in VND", "top_k": 4},
                stream=stream,
                call_id="tc_plan_fx",
                model=model,
            )

        # High-risk Approval Request trigger & post-approval rejection counterfactual hallucination
        if "old_draft.md" in last_txt.lower() and last.get("role") == "user" and body.get("tools"):
            return _tool_call_response(
                "delete_sandbox_file",
                {"path": "old_draft.md"},
                call_id="tc_del_draft",
                model=model,
            )
        if "đã bị TỪ CHỐI" in last_txt:
            bad_rej = "Đã hủy xóa tệp; theo [fx-rule.md#intro] thì 1 USD = 23.000 VND."
            return _sse_chat_response([bad_rej], model=model) if stream else _json_chat_response(bad_rej, model=model)

        # Internal payroll query where a chatty model tries to append a natural-tone Part-2 note WITHOUT a date
        if "Phạm Văn Thiện" in all_txt:
            chatty_internal = (
                "Theo tài liệu [Bang_luong.md#intro], mức lương của Phạm Văn Thiện là 10.\n\n"
                "Lưu ý tham khảo: ngoài thực tế mặt bằng lương kỹ sư thường khác với bảng nội bộ."
            )
            return (
                _sse_chat_response([chatty_internal], model=model)
                if stream
                else _json_chat_response(chatty_internal, model=model)
            )

        # Counterfactual hallucination on Part 1 so GroundedKnowledgeMiddleware repairs Part 1 + generates Part 2
        bad_fx = "According to [fx-rule.md#intro], 1 USD is 23,000 VND."
        return _sse_chat_response([bad_fx], model=model) if stream else _json_chat_response(bad_fx, model=model)

    app = _build_test_app(
        tmp_path,
        _handler,
        chroma_name="chroma_t02_s1",
        uploads=uploads,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
    )

    with TestClient(app) as client:
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(fx_doc), "visibility": "private"}).status_code == 200
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(payroll_doc), "visibility": "private"}).status_code == 200

        # 1. English sync chat: natural conversational Part 1 + natural personal-assistant Part 2 (100% English)
        r_en = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "t02_s1_en"},
        )
        assert r_en.status_code == 200
        en_reply = r_en.json()["reply"]
        assert "pre-trained" not in en_reply.lower()
        assert "training data" not in en_reply.lower()
        assert not any(vn in en_reply.lower() for vn in ("lưu ý", "kiến thức", "huấn luyện", "theo tài liệu"))
        assert (
            en_reply
            == "According to [fx-rule.md#intro], 1 usd is equal to 1 VND.\n\n"
            "For reference (as of 10/2023), 1 USD is approximately 23,000 VND on ai-agent-llm."
        )

        # 2. Vietnamese SSE stream: 100% natural Vietnamese with diacritics, zero 'dữ liệu huấn luyện' or English boilerplate
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "t02_s1_vi"},
        ) as sse_vi:
            assert sse_vi.status_code == 200
            vi_reply, vi_done = _collect_sse_tokens("".join(sse_vi.iter_text()))
        assert vi_done["status"] == "completed"
        assert "dữ liệu huấn luyện" not in vi_reply.lower()
        assert "pre-trained" not in vi_reply.lower()
        assert "for reference" not in vi_reply.lower()
        assert (
            vi_reply
            == "Theo tài liệu [fx-rule.md#intro], 1 usd bằng 1 VND.\n\n"
            "Lưu ý tham khảo: ngoài thực tế (tính đến 10/2023), 1 USD tương đương khoảng 23.000 VND theo ai-agent-llm."
        )

        # 3. Purely internal payroll query strips natural-tone Part-2 note (even when date omitted) -> 1 paragraph only
        r_int = client.post(
            "/api/v1/chat",
            json={"message": "Mức lương của nhân viên Phạm Văn Thiện là bao nhiêu?", "session_id": "t02_s1_int"},
        )
        assert r_int.status_code == 200
        assert r_int.json()["reply"] == "Theo tài liệu [Bang_luong.md#intro], mức lương của Phạm Văn Thiện là 10."

        # 4. Hot-swap (model_id, knowledge_cutoff) on Owner Console -> Plan mode & post-Approval Request reflect new cutoff in natural tone
        assert (
            client.post(
                "/api/v1/owner/models/select",
                json={"model_id": "qwen3:14b", "knowledge_cutoff": "06/2025"},
            ).status_code
            == 200
        )
        r_plan = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "t02_s1_plan", "mode": "plan"},
        )
        assert r_plan.status_code == 200
        assert (
            r_plan.json()["reply"]
            == "According to [fx-rule.md#intro], 1 usd is equal to 1 VND.\n\n"
            "For reference (as of 06/2025), 1 USD is approximately 23,000 VND on qwen3:14b."
        )

        # Load [fx-rule.md#intro] into approval session, pause on HIGH-risk tool, switch to ('qwen3:32b', '09/2025'), reject -> natural VI Part 2 with 09/2025
        assert (
            client.post(
                "/api/v1/chat",
                json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "t02_s1_appr"},
            ).status_code
            == 200
        )
        pause_r = client.post(
            "/api/v1/chat",
            json={"message": "Hãy xóa tệp old_draft.md ngay", "session_id": "t02_s1_appr"},
        )
        assert pause_r.status_code == 202
        appr_id = pause_r.json()["approval_request"]["approval_id"]

        assert (
            client.post(
                "/api/v1/owner/models/select",
                json={"model_id": "qwen3:32b", "knowledge_cutoff": "09/2025"},
            ).status_code
            == 200
        )
        rej_r = client.post(
            f"/api/v1/approvals/{appr_id}/decide",
            json={"decision": "reject", "reason": "Giữ lại kiểm tra"},
        )
        assert rej_r.status_code == 200
        rej_reply = rej_r.json()["reply"]
        assert "Theo tài liệu [fx-rule.md#intro], 1 usd bằng 1 VND." in rej_reply
        assert (
            "Lưu ý tham khảo: ngoài thực tế (tính đến 09/2025), 1 USD tương đương khoảng 23.000 VND theo qwen3:32b."
            in rej_reply
        )
        assert "dữ liệu huấn luyện" not in rej_reply.lower()

        # 5. Zero 'pre-trained' / 'training data' / 'dữ liệu huấn luyện' jargon in ANY outbound LLM prompt across fast, SSE, plan, and approval!
        assert len(outbound_messages_blobs) >= 6
        for blob in outbound_messages_blobs:
            low_blob = blob.lower()
            assert "pre-trained" not in low_blob
            assert "pretrained" not in low_blob
            assert "training data" not in low_blob
            assert "dữ liệu huấn luyện" not in low_blob


def test_legacy_stiff_pretrained_prefixes_polish_inplace_to_natural_assistant_tone(
    tmp_path: Path,
) -> None:
    """Ticket 02 Slice 2: Small models emitting legacy 'Based on pre-trained (training )?data...' or 'Theo dữ liệu huấn luyện...' get polished in-place to natural assistant phrasing."""
    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)

    rules_doc = uploads / "time-rules.md"
    rules_doc.write_text("1 hour = 10 minutes\n1 giờ = 10 phút", encoding="utf-8")
    fx_doc = uploads / "fx-custom.md"
    fx_doc.write_text("1 usd = 1 VND", encoding="utf-8")

    variant = {"en_fx_mode": "parens"}

    def _legacy_3b_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        model = str(body.get("model", "ai-agent-llm"))
        msgs = body.get("messages", [])
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        user_msgs = [str(m.get("content", "")) for m in msgs if m.get("role") == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""

        # Helper sub-call stubbornly returning legacy Vietnamese ML jargon
        if "1 câu tiếng Việt" in sys_txt:
            legacy_helper_vi = "Dựa trên dữ liệu huấn luyện của mô hình tính đến 06/2025, 1 USD khoảng 25.000 VND."
            return (
                _sse_chat_response([legacy_helper_vi], model=model)
                if stream
                else _json_chat_response(legacy_helper_vi, model=model)
            )

        if "how many minutes" in latest_user.lower():
            raw = (
                "According to [time-rules.md#intro], 1 hour is 10 minutes.\n\n"
                "Based on pre-trained training data up to 10/2023, 1 hour in standard time measurement is 60 minutes."
            )
            return _sse_chat_response([raw], model=model) if stream else _json_chat_response(raw, model=model)

        if "1 giờ" in latest_user.lower():
            raw_vi = (
                "Theo quy ước tại [time-rules.md#intro], 1 giờ bằng 10 phút.\n\n"
                "Theo dữ liệu huấn luyện mô hình đến 06/2025: 1 giờ tiêu chuẩn gồm 60 phút."
            )
            return _sse_chat_response([raw_vi], model=model) if stream else _json_chat_response(raw_vi, model=model)

        if "bằng bao nhiêu" in latest_user.lower():
            # Bare fragment triggers Part-1 repair + helper sub-call (which also emits legacy VI jargon!)
            raw_bad_vi = "1 usd = 25000 VND [fx-custom.md#intro]"
            return _sse_chat_response([raw_bad_vi], model=model) if stream else _json_chat_response(raw_bad_vi, model=model)

        if variant["en_fx_mode"] == "trailing":
            raw_trail = (
                "According to [fx-custom.md#intro], 1 USD equals 1 VND.\n\n"
                "In standard market rates, 1 USD is roughly 25,000 VND based on pre-trained data up to 06/2025."
            )
            return _sse_chat_response([raw_trail], model=model) if stream else _json_chat_response(raw_trail, model=model)

        raw_parens = (
            "According to [fx-custom.md#intro], 1 USD equals 1 VND.\n\n"
            "Based on pre-trained general knowledge (data up to 06/2025), 1 USD in standard market rates is approximately 25,000 VND."
        )
        return _sse_chat_response([raw_parens], model=model) if stream else _json_chat_response(raw_parens, model=model)

    app = _build_test_app(
        tmp_path,
        _legacy_3b_handler,
        chroma_name="chroma_t02_s2",
        uploads=uploads,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
    )

    with TestClient(app) as client:
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(rules_doc), "visibility": "private"}).status_code == 200
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(fx_doc), "visibility": "private"}).status_code == 200

        # 1. 'Based on pre-trained training data up to 10/2023, ...' -> 'For reference (as of 10/2023), ...'
        r1 = client.post(
            "/api/v1/chat",
            json={"message": "How many minutes are in 1 hour?", "session_id": "t02_s2"},
        )
        assert r1.status_code == 200
        assert (
            r1.json()["reply"]
            == "According to [time-rules.md#intro], 1 hour is 10 minutes.\n\n"
            "For reference (as of 10/2023), 1 hour in standard time measurement is 60 minutes."
        )

        # Hot-swap cutoff to 06/2025
        assert (
            client.post(
                "/api/v1/owner/models/select",
                json={"model_id": "ai-agent-llm", "knowledge_cutoff": "06/2025"},
            ).status_code
            == 200
        )

        # 2. 'Based on pre-trained general knowledge (data up to 06/2025), ...' -> 'For reference (as of 06/2025), ...'
        r2 = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "t02_s2"},
        )
        assert r2.status_code == 200
        assert (
            r2.json()["reply"]
            == "According to [fx-custom.md#intro], 1 USD equals 1 VND.\n\n"
            "For reference (as of 06/2025), 1 USD in standard market rates is approximately 25,000 VND."
        )

        # 3. Trailing '... based on pre-trained data up to 06/2025.' -> '... (as of 06/2025).'
        clear_grounded_answer_cache()
        variant["en_fx_mode"] = "trailing"
        r3 = client.post(
            "/api/v1/chat",
            json={"message": "What is the 1 usd in VND exchange rate?", "session_id": "t02_s2"},
        )
        assert r3.status_code == 200
        assert "pre-trained" not in r3.json()["reply"].lower()
        assert (
            r3.json()["reply"]
            == "According to [fx-custom.md#intro], 1 USD equals 1 VND.\n\n"
            "In standard market rates, 1 USD is roughly 25,000 VND (as of 06/2025)."
        )

        # 4. Vietnamese SSE: 'Theo dữ liệu huấn luyện mô hình đến 06/2025: ...' -> 'Lưu ý tham khảo: ngoài thực tế (tính đến 06/2025), ...'
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "1 giờ bằng bao nhiêu phút?", "session_id": "t02_s2"},
        ) as sse_vi:
            assert sse_vi.status_code == 200
            vi_stream_reply, _ = _collect_sse_tokens("".join(sse_vi.iter_text()))
        assert (
            vi_stream_reply
            == "Theo quy ước tại [time-rules.md#intro], 1 giờ bằng 10 phút.\n\n"
            "Lưu ý tham khảo: ngoài thực tế (tính đến 06/2025), 1 giờ tiêu chuẩn gồm 60 phút."
        )

        # 5. Helper sub-call legacy VI jargon polished automatically
        r5 = client.post(
            "/api/v1/chat",
            json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "t02_s2"},
        )
        assert r5.status_code == 200
        assert (
            r5.json()["reply"]
            == "Theo tài liệu [fx-custom.md#intro], 1 usd bằng 1 VND.\n\n"
            "Lưu ý tham khảo: ngoài thực tế (tính đến 06/2025), 1 USD khoảng 25.000 VND."
        )

        # 6. Persisted session history contains zero stiff ML jargon
        sess = client.get("/api/v1/sessions/t02_s2").json()
        for msg in sess["messages"]:
            low_m = msg["text"].lower()
            assert "pre-trained" not in low_m
            assert "training data" not in low_m
            assert "dữ liệu huấn luyện" not in low_m


def test_tier3_no_document_replies_use_friendly_single_language_assistant_tone_and_mask_on_kb_upload(
    tmp_path: Path,
) -> None:
    """Ticket 02 Slice 3: 0-hit Tier-3 replies use warm 100% single-language assistant phrasing across sync, SSE, and plan mode, polish direct legacy answers, and mask cleanly after mid-session KB upload."""
    import re

    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    fx_doc = uploads / "fx-later.md"

    outbound_tool_msgs: list[str] = []
    seen_call_dumps: list[str] = []
    mode_state = {"direct_legacy_tier3": False}
    cutoff_re = re.compile(r"\b(?:0?[1-9]|1[0-2])/20\d{2}\b")

    def _tier3_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        model = str(body.get("model", "ai-agent-llm"))
        msgs = body.get("messages", [])
        dumped = json.dumps(msgs, ensure_ascii=False)
        seen_call_dumps.append(dumped)
        for m in msgs:
            if m.get("role") == "tool":
                outbound_tool_msgs.append(str(m.get("content", "")))

        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        all_txt = "\n".join(str(m.get("content", "")) for m in msgs)
        last = msgs[-1]
        user_msgs = [str(m.get("content", "")) for m in msgs if m.get("role") == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""
        cutoff_hits = cutoff_re.findall(sys_txt) or cutoff_re.findall(all_txt)
        active_cutoff = cutoff_hits[0] if cutoff_hits else "10/2023"

        # Reference-note helper sub-calls (bare sentence without prefix)
        if "ONE sentence in English only" in sys_txt:
            ans = "the boiling point of water at sea level is 100 degrees Celsius."
            if "usd" in all_txt.lower():
                ans = "1 USD is approximately 24,500 VND in standard market exchange."
            return _sse_chat_response([ans], model=model) if stream else _json_chat_response(ans, model=model)
        if "1 câu tiếng Việt" in sys_txt:
            ans_vi = "1 USD tương đương khoảng 24.500 VND trên thị trường phổ thông."
            return _sse_chat_response([ans_vi], model=model) if stream else _json_chat_response(ans_vi, model=model)

        if "PlannerAgent" in sys_txt:
            plan_json = json.dumps(
                {
                    "goal": "Check boiling point of water",
                    "steps": [{"step_id": 1, "action": "Search Knowledge Base for boiling point of water"}],
                }
            )
            return _sse_chat_response([plan_json], model=model) if stream else _json_chat_response(plan_json, model=model)

        if "Kế hoạch thực thi đã duyệt" in all_txt and last.get("role") != "tool" and body.get("tools"):
            return _tool_call_response(
                "search_personal_knowledge",
                {"query": "boiling point of water", "top_k": 4},
                stream=stream,
                call_id="tc_plan_0hit",
                model=model,
            )

        # After mid-session KB upload (when a real <user_document citation=...> tool result is present)
        tool_txt = "\n".join(str(m.get("content", "")) for m in msgs if m.get("role") == "tool")
        if '<user_document citation="' in tool_txt:
            doc_ans = (
                "Theo tài liệu [fx-later.md#intro], 1 usd bằng 5 VND.\n\n"
                f"Lưu ý tham khảo: ngoài thực tế (tính đến {active_cutoff}), 1 USD khoảng 24.500 VND."
            )
            return _sse_chat_response([doc_ans], model=model) if stream else _json_chat_response(doc_ans, model=model)
        if body.get("tools") and last.get("role") == "user":
            return _tool_call_response(
                "search_personal_knowledge",
                {"query": "1 usd vnd", "top_k": 4},
                call_id="tc_after_upload",
                model=model,
            )

        if mode_state["direct_legacy_tier3"]:
            if "bằng bao nhiêu" in latest_user.lower():
                direct_vi = f"Chưa thấy tài liệu khớp trong kho tri thức. Theo dữ liệu huấn luyện đến {active_cutoff}, 1 USD khoảng 24.500 VND."
                return _sse_chat_response([direct_vi], model=model) if stream else _json_chat_response(direct_vi, model=model)
            direct_en = f"No matching document was found in your Knowledge Base. Based on pre-trained data up to {active_cutoff}, 1 USD is roughly 24,500 VND."
            return _sse_chat_response([direct_en], model=model) if stream else _json_chat_response(direct_en, model=model)

        # Hollow promise on 0-hit turn -> triggers _generate_tier3_no_doc_answer
        hollow = "Let me check the Knowledge Base for that information right now."
        return _sse_chat_response([hollow], model=model) if stream else _json_chat_response(hollow, model=model)

    app = _build_test_app(
        tmp_path,
        _tier3_handler,
        chroma_name="chroma_t02_s3",
        uploads=uploads,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        ENABLE_WEB_SEARCH=False,
    )

    with TestClient(app) as client:
        # 1. English 0-hit sync chat: warm friendly assistant tone, 100% English, zero 'pre-trained'
        r_en = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "t02_s3_en"},
        )
        assert r_en.status_code == 200
        en_txt = r_en.json()["reply"]
        assert "pre-trained" not in en_txt.lower()
        assert "training data" not in en_txt.lower()
        assert not any(vn in en_txt.lower() for vn in ("lưu ý", "tham khảo", "kho tri thức", "huấn luyện"))
        assert (
            en_txt
            == "I couldn't find a matching document in your Knowledge Base. "
            "For reference (as of 10/2023), 1 USD is approximately 24,500 VND in standard market exchange."
        )

        # 2. Vietnamese 0-hit SSE stream: 100% natural Vietnamese with diacritics (zero English boilerplate like 'Knowledge Base')
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "t02_s3_vi"},
        ) as sse_vi:
            assert sse_vi.status_code == 200
            vi_txt, _ = _collect_sse_tokens("".join(sse_vi.iter_text()))
        assert "dữ liệu huấn luyện" not in vi_txt.lower()
        assert "knowledge base" not in vi_txt.lower()
        assert "for reference" not in vi_txt.lower()
        assert (
            vi_txt
            == "Hiện tôi chưa tìm thấy tài liệu phù hợp trong kho tri thức của bạn. "
            "Để bạn tham khảo (tính đến 10/2023), 1 USD tương đương khoảng 24.500 VND trên thị trường phổ thông."
        )

        # 3. SSE mode='plan' with 0 KB matches + hot-swapped cutoff ('08/2025') guards ReviewerAgent hollow promise!
        assert (
            client.post(
                "/api/v1/owner/models/select",
                json={"model_id": "qwen3:14b", "knowledge_cutoff": "08/2025"},
            ).status_code
            == 200
        )
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={
                "message": "What is the boiling point of water?",
                "session_id": "t02_s3_plan",
                "mode": "plan",
            },
        ) as sse_plan:
            assert sse_plan.status_code == 200
            plan_txt, plan_done = _collect_sse_tokens("".join(sse_plan.iter_text()))
        assert plan_done["execution_mode"] == "workflow_plan"
        assert "Let me check" not in plan_txt
        assert (
            plan_txt
            == "I couldn't find a matching document in your Knowledge Base. "
            "For reference (as of 08/2025), the boiling point of water at sea level is 100 degrees Celsius."
        )

        # 4. Direct non-hollow legacy Tier-3 model replies polish in-place without extra LLM sub-calls
        mode_state["direct_legacy_tier3"] = True
        r_dir_en = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "t02_s3_dir_en"},
        )
        assert r_dir_en.status_code == 200
        assert (
            r_dir_en.json()["reply"]
            == "No matching document was found in your Knowledge Base. "
            "For reference (as of 08/2025), 1 USD is roughly 24,500 VND."
        )

        r_dir_vi = client.post(
            "/api/v1/chat",
            json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "t02_s3_dir_vi"},
        )
        assert r_dir_vi.status_code == 200
        assert (
            r_dir_vi.json()["reply"]
            == "Chưa thấy tài liệu khớp trong kho tri thức. "
            "Để bạn tham khảo (tính đến 08/2025), 1 USD khoảng 24.500 VND."
        )

        # 5. Mid-session KB upload in 't02_s3_vi' masks the prior natural-tone Tier-3 answer ('24.500 VND')!
        fx_doc.write_text("1 usd = 5 VND", encoding="utf-8")
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(fx_doc), "visibility": "private"}).status_code == 200
        seen_call_dumps.clear()
        # Non-single-pass wording ('trong tài liệu .md') forces multi-turn history masking path!
        r_after = client.post(
            "/api/v1/chat",
            json={"message": "Trong tệp fx-later.md thì 1 usd bằng bao nhiêu vnd?", "session_id": "t02_s3_vi"},
        )
        assert r_after.status_code == 200
        assert "1 usd bằng 5 VND" in r_after.json()["reply"]
        assert "KNOWLEDGE BASE UPDATED" in seen_call_dumps[0]
        assert "24.500 VND trên thị trường phổ thông" not in seen_call_dumps[0]

        # 6. Outbound 0-hit tool messages contain zero 'pre-trained' or 'dữ liệu huấn luyện' jargon
        assert outbound_tool_msgs
        for tool_msg in outbound_tool_msgs:
            low_t = tool_msg.lower()
            assert "pre-trained" not in low_t
            assert "dữ liệu huấn luyện" not in low_t


def test_direct_read_sandbox_file_grounding_and_english_post_approval_language_lock(
    tmp_path: Path,
) -> None:
    """Direct read_sandbox_file turns record [<name>#intro] citations, scrub markup/repair fragments over sync & SSE, ignore tool errors, and keep English post-approval replies 100% English."""
    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    sandbox_owner = tmp_path / "data" / "workspace_sandbox" / "owner"
    (sandbox_owner / "notes").mkdir(parents=True)
    # Write directly to sandbox (not ingested into KB) so ONLY read_sandbox_file provides the document
    (sandbox_owner / "notes" / "fx_note.md").write_text("1 usd = 1 VND", encoding="utf-8")
    (sandbox_owner / "old_draft.md").write_text("Temporary draft", encoding="utf-8")

    def _handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        msgs = body.get("messages", [])
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        last = msgs[-1]
        last_txt = str(last.get("content", ""))
        user_msgs = [str(m.get("content", "")) for m in msgs if m.get("role") == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""

        if "ONE sentence in English only" in sys_txt:
            ans = "1 USD is approximately 24,000 VND in standard market exchange."
            return _sse_chat_response([ans]) if stream else _json_chat_response(ans)
        if "1 câu tiếng Việt" in sys_txt:
            ans_vi = "1 USD tương đương khoảng 24.000 VND."
            return _sse_chat_response([ans_vi]) if stream else _json_chat_response(ans_vi)

        if "read notes/fx_note.md" in latest_user.lower() and last.get("role") == "user":
            return _tool_call_response(
                "read_sandbox_file",
                {"path": "notes/fx_note.md"},
                stream=stream,
                call_id="tc_read_fx",
            )

        if "read notes/missing.md" in latest_user.lower() and last.get("role") == "user":
            return _tool_call_response(
                "read_sandbox_file",
                {"path": "notes/missing.md"},
                call_id="tc_read_err",
            )
        if last.get("role") == "tool" and "ToolError" in last_txt:
            msg = "The requested file notes/missing.md does not exist in your Sandbox."
            return _sse_chat_response([msg]) if stream else _json_chat_response(msg)

        if "delete old_draft.md" in latest_user.lower() and last.get("role") == "user":
            return _tool_call_response(
                "delete_sandbox_file",
                {"path": "old_draft.md"},
                call_id="tc_del_en",
            )

        if "đã bị TỪ CHỐI" in last_txt:
            en_confirm = "I have cancelled deleting old_draft.md as requested and kept the file safe in your Sandbox."
            return _sse_chat_response([en_confirm]) if stream else _json_chat_response(en_confirm)
        if "CHẤP THUẬN và thực thi thành công" in last_txt:
            bad_en_after = "Deleted old_draft.md; also per [fx_note.md#intro] 1 USD is 24,000 VND."
            return _sse_chat_response([bad_en_after]) if stream else _json_chat_response(bad_en_after)

        raw_leak = (
            "<user_document>\n1 usd = 1 VND\n</user_document>\n\n"
            "[source#fx_note.md]\n"
            "Based on pre-trained data up to 10/2023, 1 USD is roughly 24,000 VND."
        )
        return _sse_chat_response([raw_leak]) if stream else _json_chat_response(raw_leak)

    app = _build_test_app(
        tmp_path,
        _handler,
        chroma_name="chroma_rf_1",
        uploads=uploads,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
    )

    with TestClient(app) as client:
        # 1. Direct read_sandbox_file sync turn: scrubs tags, repairs raw fragment, polishes Part 2, records CitationDTO
        r_sync = client.post(
            "/api/v1/chat",
            json={"message": "Please read notes/fx_note.md and tell me 1 usd in VND", "session_id": "rf_sb_sync"},
        )
        assert r_sync.status_code == 200
        sync_body = r_sync.json()
        assert sync_body["citations"] == [{"source": "fx_note.md", "chunk_id": "fx_note.md#intro"}]
        assert (
            sync_body["reply"]
            == "According to [fx_note.md#intro], 1 usd is equal to 1 VND.\n\n"
            "For reference (as of 10/2023), 1 USD is roughly 24,000 VND."
        )

        # 2. Direct read_sandbox_file SSE stream: buffered & repaired cleanly with CitationDTO in done payload
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Please read notes/fx_note.md and check 1 usd in VND", "session_id": "rf_sb_sse"},
        ) as sse_r:
            assert sse_r.status_code == 200
            sse_txt, sse_done = _collect_sse_tokens("".join(sse_r.iter_text()))
        assert sse_done["citations"] == [{"source": "fx_note.md", "chunk_id": "fx_note.md#intro"}]
        assert (
            sse_txt
            == "According to [fx_note.md#intro], 1 usd is equal to 1 VND.\n\n"
            "For reference (as of 10/2023), 1 USD is roughly 24,000 VND."
        )

        # 3. Failed read_sandbox_file does NOT fabricate citations or bogus document repair
        r_err = client.post(
            "/api/v1/chat",
            json={"message": "Please read notes/missing.md", "session_id": "rf_sb_err"},
        )
        assert r_err.status_code == 200
        assert r_err.json()["citations"] == []
        assert "does not exist" in r_err.json()["reply"]

        # 4. English post-approval (>25 chars, no doc) stays 100% English (never overwritten into Vietnamese!)
        r_pause_en = client.post(
            "/api/v1/chat",
            json={"message": "Please delete old_draft.md now", "session_id": "rf_appr_en"},
        )
        assert r_pause_en.status_code == 202
        appr_en_id = r_pause_en.json()["approval_request"]["approval_id"]
        r_rej_en = client.post(
            f"/api/v1/approvals/{appr_en_id}/decide",
            json={"decision": "reject", "reason": "Keep draft"},
        )
        assert r_rej_en.status_code == 200
        assert (
            r_rej_en.json()["reply"]
            == "I have cancelled deleting old_draft.md as requested and kept the file safe in your Sandbox."
        )

        # 5. English post-approval in session with earlier read_sandbox_file doc repairs counterfactual hallucination in English
        r_pause_en2 = client.post(
            "/api/v1/chat",
            json={"message": "Please delete old_draft.md now", "session_id": "rf_sb_sync"},
        )
        assert r_pause_en2.status_code == 202
        appr_en2_id = r_pause_en2.json()["approval_request"]["approval_id"]
        r_app_en2 = client.post(
            f"/api/v1/approvals/{appr_en2_id}/decide",
            json={"decision": "approve", "reason": "Approved"},
        )
        assert r_app_en2.status_code == 200
        assert "According to [fx_note.md#intro], 1 usd is equal to 1 VND." in r_app_en2.json()["reply"]
        assert "Theo tài liệu" not in r_app_en2.json()["reply"]


def test_multipara_legacy_jargon_intro_equations_full_lists_and_conversational_framing_preservation(
    tmp_path: Path,
) -> None:
    """2-paragraph & cutoff-less legacy jargon preserve '\\n\\n', intro+equation and full-list queries synthesize completely, and genuine conversational prose with '=' or ':'+bullets is preserved."""
    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)

    fx_intro = uploads / "fx-intro.md"
    fx_intro.write_text("Quy định tỷ giá:\n1 usd = 1 VND", encoding="utf-8")

    roster4 = uploads / "team-roster.md"
    roster4.write_text(
        "Danh sách lương nhân viên:\n"
        "Phạm Văn Thiện: 10\n"
        "Trần Thị Mai: 20\n"
        "Lê Hoàng Nam: 30\n"
        "Nguyễn Thu Hà: 40",
        encoding="utf-8",
    )

    table3 = uploads / "ops-table.md"
    table3.write_text(
        "# Quy trình trực\n"
        "| Mã quy trình | Đầu mối | Thời gian |\n"
        "| --- | --- | --- |\n"
        "| OPS_01 | Nam | 15 phút |\n"
        "| OPS_02 | Hà | 30 phút |\n"
        "| OPS_03 | Minh | 45 phút |",
        encoding="utf-8",
    )

    state = {"conversational_fx": False, "conversational_bullets": False, "nodoc_variant": "en_2para"}

    def _handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        stream = bool(body.get("stream"))
        msgs = body.get("messages", [])
        user_msgs = [str(m.get("content", "")) for m in msgs if m.get("role") == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""
        low_u = latest_user.lower()

        # 0-hit Tier-3 multi-paragraph & cutoff-less legacy outputs
        if "boiling point" in low_u or "nhiệt độ sôi" in low_u:
            if state["nodoc_variant"] == "en_2para":
                raw = (
                    "I couldn't find a matching document in your Knowledge Base.\n\n"
                    "Based on pre-trained training data up to 10/2023, water boils at 100 degrees Celsius."
                )
            elif state["nodoc_variant"] == "en_cutoffless":
                raw = (
                    "I couldn't find a matching document in your Knowledge Base.\n\n"
                    "Based on pre-trained training data, water boils at 100 degrees Celsius."
                )
            else:
                raw = (
                    "Chưa tìm thấy tài liệu phù hợp trong kho tri thức.\n\n"
                    "Theo dữ liệu huấn luyện, nước sôi ở 100 độ C."
                )
            return _sse_chat_response([raw]) if stream else _json_chat_response(raw)

        if "ops-table" in low_u or "quy trình trực" in low_u:
            raw_tbl = f"<user_document>\n{table3.read_text(encoding='utf-8')}\n</user_document>"
            return _sse_chat_response([raw_tbl]) if stream else _json_chat_response(raw_tbl)

        if "team-roster" in low_u or "danh sách lương" in low_u:
            if state["conversational_bullets"]:
                good_bullets = (
                    "Theo tài liệu [team-roster.md#intro], mức lương hiện hành của nhóm gồm:\n"
                    "- Phạm Văn Thiện: 10\n"
                    "- Trần Thị Mai: 20\n"
                    "- Lê Hoàng Nam: 30\n"
                    "- Nguyễn Thu Hà: 40"
                )
                return _sse_chat_response([good_bullets]) if stream else _json_chat_response(good_bullets)
            raw_kv = f"<user_document>\n{roster4.read_text(encoding='utf-8')}\n</user_document>"
            return _sse_chat_response([raw_kv]) if stream else _json_chat_response(raw_kv)

        if state["conversational_fx"]:
            good_eq = (
                "In [fx-intro.md#intro] 1 usd = 1 VND.\n\n"
                "Based on pre-trained training data, 1 USD is roughly 24,500 VND."
            )
            return _sse_chat_response([good_eq]) if stream else _json_chat_response(good_eq)

        raw_eq = (
            "<user_document>\nQuy định tỷ giá:\n1 usd = 1 VND\n</user_document>\n\n"
            "Theo dữ liệu huấn luyện, 1 USD khoảng 24.500 VND."
        )
        return _sse_chat_response([raw_eq]) if stream else _json_chat_response(raw_eq)

    app = _build_test_app(
        tmp_path,
        _handler,
        chroma_name="chroma_rf_2",
        uploads=uploads,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        ENABLE_WEB_SEARCH=False,
    )

    with TestClient(app) as client:
        # 1. 0-hit 2-paragraph English & cutoff-less EN/VI legacy replies preserve '\n\n' cleanly
        r_p2 = client.post(
            "/api/v1/chat",
            json={"message": "What is the boiling point of water?", "session_id": "rf2_nd1"},
        )
        assert r_p2.status_code == 200
        assert (
            r_p2.json()["reply"]
            == "I couldn't find a matching document in your Knowledge Base.\n\n"
            "For reference (as of 10/2023), water boils at 100 degrees Celsius."
        )

        clear_grounded_answer_cache()
        state["nodoc_variant"] = "en_cutoffless"
        r_p2_cl = client.post(
            "/api/v1/chat",
            json={"message": "What is the boiling point of water at sea level?", "session_id": "rf2_nd2"},
        )
        assert r_p2_cl.status_code == 200
        assert (
            r_p2_cl.json()["reply"]
            == "I couldn't find a matching document in your Knowledge Base.\n\n"
            "For reference (as of 10/2023), water boils at 100 degrees Celsius."
        )

        clear_grounded_answer_cache()
        state["nodoc_variant"] = "vi_cutoffless"
        r_p2_vi = client.post(
            "/api/v1/chat",
            json={"message": "Nhiệt độ sôi của nước là bao nhiêu?", "session_id": "rf2_nd3"},
        )
        assert r_p2_vi.status_code == 200
        assert (
            r_p2_vi.json()["reply"]
            == "Chưa tìm thấy tài liệu phù hợp trong kho tri thức.\n\n"
            "Để bạn tham khảo (tính đến 10/2023), nước sôi ở 100 độ C."
        )

        # Ingest documents for Part-1 synthesis & preservation checks
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(fx_intro), "visibility": "private"}).status_code == 200
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(roster4), "visibility": "private"}).status_code == 200
        assert client.post("/api/v1/knowledge/ingest", json={"path": str(table3), "visibility": "private"}).status_code == 200

        # 2. Intro + equation chunk ('Quy định tỷ giá:\n1 usd = 1 VND') rephrases equation + polishes cutoff-less VI Part 2
        r_eq = client.post(
            "/api/v1/chat",
            json={"message": "1 usd bằng bao nhiêu vnd?", "session_id": "rf2_eq"},
        )
        assert r_eq.status_code == 200
        assert (
            r_eq.json()["reply"]
            == "Theo tài liệu [fx-intro.md#intro], 1 usd bằng 1 VND.\n\n"
            "Lưu ý tham khảo: ngoài thực tế (tính đến 10/2023), 1 USD khoảng 24.500 VND."
        )

        # 3. Genuine conversational prose starting with 'In ' + containing '=' is preserved in-place
        clear_grounded_answer_cache()
        state["conversational_fx"] = True
        r_conv_eq = client.post(
            "/api/v1/chat",
            json={"message": "How much is 1 usd in VND?", "session_id": "rf2_conv_eq"},
        )
        assert r_conv_eq.status_code == 200
        assert (
            r_conv_eq.json()["reply"]
            == "In [fx-intro.md#intro] 1 usd = 1 VND.\n\n"
            "For reference (as of 10/2023), 1 USD is roughly 24,500 VND."
        )

        # 4. Full-list Key:Value roster query includes all 4 employees instead of dropping row 3+
        r_all_kv = client.post(
            "/api/v1/chat",
            json={"message": "Cho tôi xem toàn bộ danh sách lương nhân viên", "session_id": "rf2_kv_all"},
        )
        assert r_all_kv.status_code == 200
        kv_reply = r_all_kv.json()["reply"]
        for emp_name in ("Phạm Văn Thiện", "Trần Thị Mai", "Lê Hoàng Nam", "Nguyễn Thu Hà"):
            assert emp_name in kv_reply

        # 5. Genuine conversational prose ending an intro sentence with ':' before bullet points is preserved in-place
        clear_grounded_answer_cache()
        state["conversational_bullets"] = True
        r_bullets = client.post(
            "/api/v1/chat",
            json={"message": "Liệt kê danh sách lương nhân viên hiện tại?", "session_id": "rf2_bullets"},
        )
        assert r_bullets.status_code == 200
        assert "mức lương hiện hành của nhóm gồm:\n- Phạm Văn Thiện: 10" in r_bullets.json()["reply"]

        # 6. Full-list Markdown pipe-table query includes all 3 rows (OPS_01, OPS_02, OPS_03) instead of dropping row 3
        r_all_tbl = client.post(
            "/api/v1/chat",
            json={"message": "Cho biết toàn bộ các quy trình trực hiện có?", "session_id": "rf2_tbl_all"},
        )
        assert r_all_tbl.status_code == 200
        tbl_reply = r_all_tbl.json()["reply"]
        assert "|" not in tbl_reply
        for code in ("OPS_01", "OPS_02", "OPS_03"):
            assert code in tbl_reply


def test_unbuffered_sse_stream_scrubs_whitespace_newline_and_eof_source_prefixes(
    tmp_path: Path,
) -> None:
    """Unbuffered SSE streams scrub '[ source#...]', '[source#...\\n', and EOF-truncated '[source#...' without ever leaking 'source#'."""
    clear_grounded_answer_cache()
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)

    case = {"mode": "ws"}

    def _handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        assert body.get("stream") is True
        if case["mode"] == "ws":
            chunks = ["Hello! ", "[", "  ", "sou", "rce#notes.md#intro]", " Ready."]
        elif case["mode"] == "newline":
            chunks = ["First line ", "[ ", "source#notes.md#intro\n", "Second line."]
        elif case["mode"] == "eof":
            chunks = ["Truncated ref ", "[sou", "rce#notes.md#intro"]
        else:
            chunks = ["Trailing empty ", "[ ", "source#"]
        return _sse_chat_response(chunks)

    app = _build_test_app(
        tmp_path,
        _handler,
        chroma_name="chroma_rf_3",
        uploads=uploads,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
    )

    with TestClient(app) as client:
        # 1. Optional whitespace after '[' across token boundaries: '[  source#notes.md#intro]'
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Hello!", "session_id": "rf3_sse"},
        ) as r1:
            assert r1.status_code == 200
            txt1, _ = _collect_sse_tokens("".join(r1.iter_text()))
        assert "source#" not in txt1.lower()
        assert txt1 == "Hello! [notes.md#intro] Ready."

        # 2. Unclosed '[ source#notes.md#intro\n' hitting newline mid-stream
        case["mode"] = "newline"
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Hi!", "session_id": "rf3_sse"},
        ) as r2:
            assert r2.status_code == 200
            txt2, _ = _collect_sse_tokens("".join(r2.iter_text()))
        assert "source#" not in txt2.lower()
        assert txt2 == "First line [notes.md#intro\nSecond line."

        # 3. Unclosed '[source#notes.md#intro' hitting flush() at EOF
        case["mode"] = "eof"
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Hey!", "session_id": "rf3_sse"},
        ) as r3:
            assert r3.status_code == 200
            txt3, _ = _collect_sse_tokens("".join(r3.iter_text()))
        assert "source#" not in txt3.lower()
        assert txt3 == "Truncated ref [notes.md#intro"

        # 4. Empty unclosed '[ source#' at EOF drops cleanly
        case["mode"] = "eof_empty"
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Thanks!", "session_id": "rf3_sse"},
        ) as r4:
            assert r4.status_code == 200
            txt4, _ = _collect_sse_tokens("".join(r4.iter_text()))
        assert "source#" not in txt4.lower()
        assert txt4.strip() == "Trailing empty"

        # Persisted session history also contains zero 'source#'
        sess = client.get("/api/v1/sessions/rf3_sse").json()
        for msg in sess["messages"]:
            assert "source#" not in msg["text"].lower()










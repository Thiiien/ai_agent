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
    chat_client = OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_ngr_s1"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_topic_embed,
    )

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
            "Based on pre-trained data up to 10/2023, 1 USD is approximately 23,000 VND."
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

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_raw_fragment_3b_handler)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_ngr_s2"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_topic_embed,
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
            tc = {
                "id": "tc_write_note",
                "type": "function",
                "function": {
                    "name": "write_personal_note",
                    "arguments": json.dumps(
                        {
                            "filename": "quy_trinh_truc.md",
                            "content": sandbox_table_md,
                            "append": False,
                        },
                        ensure_ascii=False,
                    ),
                },
            }
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-tc-w",
                    "object": "chat.completion",
                    "created": 1700001000,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {"role": "assistant", "content": None, "tool_calls": [tc]},
                        }
                    ],
                },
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

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    oa = AsyncOpenAI(
        api_key="local",
        base_url="http://ollama.local/v1",
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(_roster_and_table_handler)
        ),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="ai-agent-llm", async_client=oa)
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_ngr_s3"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_topic_embed,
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
            tcs = [
                {
                    "index": 0,
                    "id": "tc_plan_kb",
                    "type": "function",
                    "function": {
                        "name": "search_personal_knowledge",
                        "arguments": json.dumps({"query": q_target, "top_k": 4}),
                    },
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
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {"role": "assistant", "content": None, "tool_calls": tcs},
                        }
                    ],
                },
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

    plan_settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data_plan",
        sandbox_dir=tmp_path / "data_plan" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    plan_client_llm = OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=AsyncOpenAI(
            api_key="local",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(_plan_handler)),
            max_retries=0,
        ),
    )
    plan_app = create_app(
        settings=plan_settings,
        chat_client=plan_client_llm,
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_ngr_s4_plan")),
        embed_fn=_topic_embed,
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

    tl_settings = Settings(
        _env_file=None,
        LOCAL_LLM_MODEL_ID="strict-notools:7b",
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        ENABLE_WEB_SEARCH=True,
        data_dir=tmp_path / "data_tl",
        sandbox_dir=tmp_path / "data_tl" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    tl_llm = OpenAIChatCompletionClient(
        model="strict-notools:7b",
        async_client=AsyncOpenAI(
            api_key="local",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(_strict_toolless_handler)),
            max_retries=0,
        ),
    )
    tl_app = create_app(
        settings=tl_settings,
        chat_client=tl_llm,
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_ngr_s4_tl")),
        embed_fn=_topic_embed,
        web_transport=httpx.MockTransport(_mock_web),
        dns_resolver=lambda host: ["93.184.216.34"],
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




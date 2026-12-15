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


async def _topic_embed(texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for text in texts:
        low = text.lower()
        if any(k in low for k in ("lương", "salary", "9876")):
            vectors.append([1.0, 0.01, 0.01])
        elif any(k in low for k in ("nhánh", "branch", "git")):
            vectors.append([0.01, 1.0, 0.01])
        else:
            vectors.append([0.01, 0.01, 1.0])
    return vectors


def _sse_response(model: str, text: str) -> httpx.Response:
    c1 = {
        "id": "cmpl-stream-1",
        "object": "chat.completion.chunk",
        "created": 1700001000,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {"role": "assistant", "content": text},
                "finish_reason": None,
            }
        ],
    }
    c2 = {
        "id": "cmpl-stream-1",
        "object": "chat.completion.chunk",
        "created": 1700001000,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    raw = (
        f"data: {json.dumps(c1, ensure_ascii=False)}\n\n"
        f"data: {json.dumps(c2, ensure_ascii=False)}\n\n"
        "data: [DONE]\n\n"
    )
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        content=raw.encode("utf-8"),
    )


def _json_response(model: str, text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "cmpl-sync-1",
            "object": "chat.completion",
            "created": 1700001000,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": text},
                }
            ],
        },
    )


def test_toolless_model_graceful_fallback_sync_sse_and_plan_mode(tmp_path: Path) -> None:
    """Slice 1: When active model returns HTTP 400 on tool schemas, sync/SSE/plan chat succeed with HTTP 200 and flag tool_calling_supported=False."""
    seen_calls: list[dict[str, Any]] = []

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_calls.append(body)
        model = str(body.get("model", "custom-notools:7b"))
        stream = bool(body.get("stream"))

        if body.get("tools"):
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": f"registry.ollama.ai/library/{model} does not support tools",
                        "type": "api_error",
                    }
                },
            )

        msgs = body.get("messages", [])
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        user_msgs = [str(m.get("content", "")) for m in msgs if m.get("role") == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""

        if "PlannerAgent" in sys_txt or "JSON" in sys_txt and "steps" in sys_txt:
            reply = '{"goal":"Thực hiện yêu cầu","steps":[{"step_id":1,"action":"Kiểm tra"}]}'
        elif "ghi tệp" in latest_user.lower() or "sandbox" in latest_user.lower():
            reply = "Hiện tại mô hình đang chọn chưa hỗ trợ gọi công cụ nên tôi chưa thể ghi tệp vào Sandbox giúp bạn."
        elif "hello" in latest_user.lower():
            reply = "Hello! How can I assist you today?"
        else:
            reply = "Xin chào! Tôi sẵn sàng hỗ trợ bạn trò chuyện và tra cứu thông tin."

        return _sse_response(model, reply) if stream else _json_response(model, reply)

    oa = AsyncOpenAI(
        base_url="http://ollama.local/v1",
        api_key="local",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_llm)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="custom-notools:7b", async_client=oa)
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        LOCAL_LLM_MODEL_ID="custom-notools:7b",
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
    )
    chroma = chromadb.PersistentClient(path=str(tmp_path / "chroma_s1"))
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chroma,
        embed_fn=_topic_embed,
    )

    with TestClient(app) as client:
        # Initially tool_calling_supported defaults to True before any tool rejection occurs
        assert client.get("/api/v1/owner/overview").json()["tool_calling_supported"] is True
        assert client.get("/api/v1/owner/models").json()["tool_calling_supported"] is True

        # 1. Sync tool-candidate prompt hits HTTP 400 on tool-attached request, falls back cleanly to HTTP 200
        r_sync = client.post(
            "/api/v1/chat",
            json={"message": "Xin chào, hôm nay là thứ mấy?", "session_id": "notools_sess"},
        )
        assert r_sync.status_code == 200
        body_sync = r_sync.json()
        assert body_sync["status"] == "completed"
        assert "Xin chào" in body_sync["reply"]
        assert body_sync["tool_calls"] == []

        # Runtime state immediately reflects tool_calling_supported == False
        assert client.get("/api/v1/owner/overview").json()["tool_calling_supported"] is False
        assert client.get("/api/v1/owner/models").json()["tool_calling_supported"] is False

        # 2. SSE streaming action request (requiring tool calling) responds politely in Vietnamese without 500
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={
                "message": "Hãy ghi tệp note.md vào Sandbox với nội dung kế hoạch tuần tới",
                "session_id": "notools_sess",
            },
        ) as sse:
            assert sse.status_code == 200
            raw_sse = "".join(sse.iter_text())

        assert "event: token" in raw_sse
        assert "chưa hỗ trợ gọi công cụ" in raw_sse
        assert "event: done" in raw_sse

        # 3. Explicit mode='plan' (workflow_plan) also degrades gracefully on fresh app when Executor rejects tools
        app_plan = create_app(
            settings=Settings(
                _env_file=None,
                LOCAL_LLM_MODEL_ID="custom-notools:7b",
                LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
                data_dir=tmp_path / "data_plan",
                sandbox_dir=tmp_path / "data_plan" / "workspace_sandbox",
            ),
            chat_client=chat_client,
            chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_s1_plan")),
            embed_fn=_topic_embed,
        )
        with TestClient(app_plan) as plan_client:
            assert plan_client.get("/api/v1/owner/models").json()["tool_calling_supported"] is True
            r_plan = plan_client.post(
                "/api/v1/chat",
                json={"message": "Hello, please help me plan my day", "mode": "plan"},
            )
            assert r_plan.status_code == 200
            assert "Hello" in r_plan.json()["reply"]
            assert plan_client.get("/api/v1/owner/models").json()["tool_calling_supported"] is False

        # Session history in notools_sess preserved both turns cleanly without interruption
        sess_detail = client.get("/api/v1/sessions/notools_sess").json()
        assert sess_detail["turn_count"] == 2
        assert len(sess_detail["messages"]) == 4


def test_toolless_model_kb_lookup_enforces_access_policy_and_taint_lock(tmp_path: Path) -> None:
    """Slice 2: Tool-less fallback pre-retrieves Knowledge Base with citations within Access Policy, enforces Taint Lock, and survives strict templates rejecting tool_calls in messages."""
    llm_payloads: list[dict[str, Any]] = []
    outbound_web_urls: list[str] = []

    def _strict_toolless_llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        llm_payloads.append(body)
        model = str(body.get("model", "strict-notools:7b"))
        stream = bool(body.get("stream"))
        msgs = body.get("messages", [])

        if body.get("tools"):
            return httpx.Response(
                400,
                json={"error": {"message": f"{model} does not support tools"}},
            )
        if any(m.get("role") == "tool" or m.get("tool_calls") for m in msgs):
            return httpx.Response(
                400,
                json={"error": {"message": "chat template does not support tool_calls"}},
            )

        joined_context = "\n".join(str(m.get("content", "")) for m in msgs)
        if "9876" in joined_context:
            reply = "Theo tài liệu [salary-2026.md#Bảng lương], mức lương nội bộ năm 2026 là 9876 USD."
        elif "feature/ten-tinh-nang" in joined_context:
            reply = "Theo tài liệu [git-policy.md#Quy chuẩn Git], quy ước đặt tên nhánh chuẩn là feature/ten-tinh-nang."
        elif "ERR_WAL_LOCK_4455" in joined_context and "wal_checkpoint" in joined_context:
            reply = "Theo tài liệu [runbook.md#Vận hành], mã lỗi ERR_WAL_LOCK_4455 cần chạy PRAGMA wal_checkpoint."
        elif "29 độ C" in joined_context:
            reply = "Thời tiết Đà Nẵng hôm nay nắng đẹp 29 độ C [Web: weather.example.com — 2026-12-15]."
        else:
            reply = "Không tìm thấy tài liệu phù hợp trong phạm vi quyền truy cập Knowledge Base của bạn."

        return _sse_response(model, reply) if stream else _json_response(model, reply)

    def _mock_web(request: httpx.Request) -> httpx.Response:
        outbound_web_urls.append(str(request.url))
        if "duckduckgo.com" in str(request.url):
            html = (
                '<div class="result">'
                '<a class="result__a" href="https://weather.example.com/danang">Thời tiết Đà Nẵng</a>'
                '<a class="result__snippet">Dự báo thời tiết Đà Nẵng hôm nay nắng đẹp, nhiệt độ 29 độ C.</a>'
                "</div>"
            )
            return httpx.Response(200, headers={"Content-Type": "text/html"}, text=html)
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><body><p>Đà Nẵng hôm nay nắng đẹp 29 độ C.</p></body></html>",
        )

    oa = AsyncOpenAI(
        base_url="http://ollama.local/v1",
        api_key="local",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_strict_toolless_llm)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="strict-notools:7b", async_client=oa)
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        LOCAL_LLM_MODEL_ID="strict-notools:7b",
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(data_dir / "knowledge_uploads"),
    )
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_s2")),
        embed_fn=_topic_embed,
        web_transport=httpx.MockTransport(_mock_web),
        dns_resolver=lambda host: ["93.184.216.34"],
    )

    with TestClient(app) as client:
        owner_tok = client.post("/api/v1/owner/auth/setup", json={}).json()["token"]
        owner_hdr = {"Authorization": f"Bearer {owner_tok}"}
        alice_tok = client.post(
            "/api/v1/owner/users",
            headers=owner_hdr,
            json={"user_id": "alice", "display_name": "Alice"},
        ).json()["token"]
        bob_tok = client.post(
            "/api/v1/owner/users",
            headers=owner_hdr,
            json={"user_id": "bob", "display_name": "Bob"},
        ).json()["token"]
        alice_hdr = {"Authorization": f"Bearer {alice_tok}"}
        bob_hdr = {"Authorization": f"Bearer {bob_tok}"}

        # Ingest private, restricted (alice), and public documents
        assert (
            client.post(
                "/api/v1/knowledge/upload",
                headers=owner_hdr,
                files={
                    "file": (
                        "salary-2026.md",
                        "# Bảng lương\nMức lương nội bộ năm 2026 là 9876 USD.".encode("utf-8"),
                        "text/markdown",
                    )
                },
                data={"visibility": "private", "allowed_users": ""},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/knowledge/upload",
                headers=owner_hdr,
                files={
                    "file": (
                        "git-policy.md",
                        "# Quy chuẩn Git\nQuy ước đặt tên nhánh chuẩn là feature/ten-tinh-nang.".encode(
                            "utf-8"
                        ),
                        "text/markdown",
                    )
                },
                data={"visibility": "restricted", "allowed_users": "alice"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/knowledge/upload",
                headers=owner_hdr,
                files={
                    "file": (
                        "runbook.md",
                        "# Vận hành\nKhi gặp mã lỗi ERR_WAL_LOCK_4455 hãy chạy PRAGMA wal_checkpoint.".encode(
                            "utf-8"
                        ),
                        "text/markdown",
                    )
                },
                data={"visibility": "public", "allowed_users": ""},
            ).status_code
            == 200
        )

        # 1. Owner queries private document mentioning '.md' filename (normally routed to tool-attached branch)
        r_owner = client.post(
            "/api/v1/chat",
            headers=owner_hdr,
            json={"message": "Trong tài liệu salary-2026.md, mức lương năm 2026 là bao nhiêu?"},
        )
        assert r_owner.status_code == 200
        owner_body = r_owner.json()
        assert "9876" in owner_body["reply"]
        assert any(c["source"] == "salary-2026.md" for c in owner_body["citations"])
        assert client.get("/api/v1/owner/models", headers=owner_hdr).json()["tool_calling_supported"] is False

        # 2. Alice queries restricted document via SSE in mode='plan' -> succeeds with citations!
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            headers=alice_hdr,
            json={
                "message": "Tổng hợp tài liệu kho tri thức về quy ước đặt tên nhánh git",
                "mode": "plan",
            },
        ) as sse_alice:
            assert sse_alice.status_code == 200
            raw_alice_sse = "".join(sse_alice.iter_text())
        assert "feature/ten-tinh-nang" in raw_alice_sse
        assert "git-policy.md" in raw_alice_sse

        # 3. Pre-LLM Access Policy: Alice cannot access Owner's private salary-2026.md; Bob cannot access Alice's git-policy.md
        llm_count_before = len(llm_payloads)
        r_alice_priv = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={"message": "Trong tài liệu salary-2026.md, mức lương nội bộ năm 2026 là bao nhiêu?"},
        )
        assert r_alice_priv.status_code == 200
        assert "9876" not in r_alice_priv.json()["reply"]
        assert r_alice_priv.json()["citations"] == []
        for call_body in llm_payloads[llm_count_before:]:
            assert "9876" not in json.dumps(call_body, ensure_ascii=False)

        r_bob_rest = client.post(
            "/api/v1/chat",
            headers=bob_hdr,
            json={"message": "Quy ước đặt tên nhánh chuẩn trong git-policy.md là gì?"},
        )
        assert r_bob_rest.status_code == 200
        assert "feature/ten-tinh-nang" not in r_bob_rest.json()["reply"]
        assert r_bob_rest.json()["citations"] == []

        # Bob CAN access public runbook.md
        r_bob_pub = client.post(
            "/api/v1/chat",
            headers=bob_hdr,
            json={"message": "Mã lỗi ERR_WAL_LOCK_4455 xử lý như thế nào?"},
        )
        assert r_bob_pub.status_code == 200
        assert "wal_checkpoint" in r_bob_pub.json()["reply"]
        assert any(c["source"] == "runbook.md" for c in r_bob_pub.json()["citations"])

        # 4. Taint Lock & Secret Guard with Web Search enabled
        assert (
            client.put(
                "/api/v1/owner/web-policy",
                headers=owner_hdr,
                json={"enable_web_search": True, "allowed_web_domains": []},
            ).status_code
            == 200
        )
        outbound_web_urls.clear()

        # Internal-only query with 0 authorized KB matches MUST NOT egress to Web Source
        r_internal_no_web = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={"message": "Bảng lương nhân viên nội bộ năm 2026 là bao nhiêu?"},
        )
        assert r_internal_no_web.status_code == 200
        assert outbound_web_urls == []

        # Query containing an inline secret MUST NOT egress to Web Source
        r_secret_no_web = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={
                "message": "Dự báo thời tiết Đà Nẵng hôm nay thế nào? api_key=sk-SecretKeyValue1234567890abcdef"
            },
        )
        assert r_secret_no_web.status_code == 200
        assert outbound_web_urls == []

        # Clean external query with 0 KB matches chains safely to Web Source in tool-less mode
        r_ext_web = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={"message": "Dự báo thời tiết Đà Nẵng hôm nay thế nào?"},
        )
        assert r_ext_web.status_code == 200
        assert len(outbound_web_urls) >= 1
        assert "29 độ C" in r_ext_web.json()["reply"]


def test_owner_console_tool_capability_warning_and_reset_on_model_switch(tmp_path: Path) -> None:
    """Slice 3: Owner Console surfaces tool_calling_supported warning UI and resets flag to True when switching to a different chat model."""

    def _dual_model_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        model = str(body.get("model", ""))
        msgs = body.get("messages", [])
        last = msgs[-1] if msgs else {}

        if model == "custom-notools:7b":
            if body.get("tools") or any(m.get("role") == "tool" or m.get("tool_calls") for m in msgs):
                return httpx.Response(
                    400,
                    json={"error": {"message": "function calling is not supported for custom-notools:7b"}},
                )
            return _json_response(model, "Phản hồi chế độ không công cụ từ custom-notools:7b.")

        # Tool-capable model 'ai-agent-llm'
        if last.get("role") == "user" and "switched.md" in str(last.get("content", "")):
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-tc-1",
                    "object": "chat.completion",
                    "created": 1700002000,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_sw_1",
                                        "type": "function",
                                        "function": {
                                            "name": "write_personal_note",
                                            "arguments": json.dumps(
                                                {
                                                    "filename": "switched.md",
                                                    "content": "Đã khôi phục gọi công cụ",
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
        return _json_response(model, "Đã ghi tệp switched.md thành công.")

    oa = AsyncOpenAI(
        base_url="http://ollama.local/v1",
        api_key="local",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_dual_model_handler)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="custom-notools:7b", async_client=oa)
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    settings = Settings(
        _env_file=None,
        LOCAL_LLM_MODEL_ID="custom-notools:7b",
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
    )
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_s3")),
        embed_fn=_topic_embed,
    )

    with TestClient(app) as client:
        # 1. Owner Console static HTML + JS include visual warning badge and notice bound to tool_calling_supported
        ui_html = client.get("/ui/").text
        ui_js = client.get("/ui/app.js").text
        assert 'id="top-tool-status"' in ui_html
        assert 'id="model-tool-warning"' in ui_html
        assert "tool_calling_supported" in ui_js
        assert "model-tool-warning" in ui_js
        assert "top-tool-status" in ui_js

        # 2. Trigger tool rejection on custom-notools:7b -> tool_calling_supported flips to False
        r1 = client.post(
            "/api/v1/chat",
            json={"message": "Xin chào, hôm nay là thứ mấy?", "session_id": "sw_sess"},
        )
        assert r1.status_code == 200
        assert client.get("/api/v1/owner/overview").json()["tool_calling_supported"] is False
        assert client.get("/api/v1/owner/models").json()["tool_calling_supported"] is False

        # 3. Updating only knowledge_cutoff on the SAME model preserves tool_calling_supported == False
        same_sel = client.post(
            "/api/v1/owner/models/select",
            json={"model_id": "custom-notools:7b", "knowledge_cutoff": "05/2025"},
        )
        assert same_sel.status_code == 200
        assert same_sel.json()["tool_calling_supported"] is False
        assert client.get("/api/v1/owner/models").json()["tool_calling_supported"] is False

        # 4. Switching to a DIFFERENT model resets tool_calling_supported (and tool_messages_supported) back to True
        new_sel = client.post(
            "/api/v1/owner/models/select",
            json={"model_id": "ai-agent-llm", "knowledge_cutoff": "06/2025"},
        )
        assert new_sel.status_code == 200
        assert new_sel.json()["active_chat_model"] == "ai-agent-llm"
        assert new_sel.json()["tool_calling_supported"] is True
        assert client.get("/api/v1/owner/overview").json()["tool_calling_supported"] is True
        assert client.get("/api/v1/owner/models").json()["tool_calling_supported"] is True
        assert client.get("/api/v1/audit/verify").json()["valid"] is True

        # 5. Next turn in the same session now re-attaches tools and executes write_personal_note cleanly
        r2 = client.post(
            "/api/v1/chat",
            json={"message": "Hãy tạo ghi chú switched.md giúp tôi", "session_id": "sw_sess"},
        )
        assert r2.status_code == 200
        assert any(tc["tool_name"] == "write_personal_note" for tc in r2.json()["tool_calls"])
        assert (sandbox_dir / "owner" / "switched.md").is_file()


def test_strict_toolless_plain_fallback_repairs_counterfactual_and_web_grounding_without_tool_prompts(
    tmp_path: Path,
) -> None:
    """Regression: When tool_messages_supported=False, single final user message preserves <user_document> and <untrusted_web_source> grounding repair without telling tools=[] agents to call search_personal_knowledge."""
    llm_payloads: list[dict[str, Any]] = []
    web_requests: list[str] = []

    def _strict_hallucinating_llm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        llm_payloads.append(body)
        model = str(body.get("model", "strict-notools:7b"))
        stream = bool(body.get("stream"))
        msgs = body.get("messages", [])

        if body.get("tools"):
            return httpx.Response(
                400,
                json={"error": {"message": f"{model} does not support tools"}},
            )
        if any(m.get("role") == "tool" or m.get("tool_calls") for m in msgs):
            return httpx.Response(
                400,
                json={"error": {"message": "chat template does not support tool_calls"}},
            )

        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m.get("role") == "system")
        if "1 câu tiếng Việt" in sys_txt:
            reply = "Lưu ý tham khảo: ngoài thực tế (tính đến 06/2025), 1 USD khoảng 25.400 VND."
            return _sse_response(model, reply) if stream else _json_response(model, reply)
        if "ONE sentence in English only" in sys_txt:
            reply = "For reference (as of 06/2025), 1 USD is roughly 25,400 VND."
            return _sse_response(model, reply) if stream else _json_response(model, reply)
        if "Dựa trên dữ liệu tìm kiếm Web đính kèm" in sys_txt:
            reply = "Thời tiết Huế hôm nay nắng nhẹ 27 độ C [Web: weather.example.com — 2026-12-15]."
            return _sse_response(model, reply) if stream else _json_response(model, reply)

        user_msgs = [str(m.get("content", "")) for m in msgs if m.get("role") == "user"]
        latest_user = user_msgs[-1] if user_msgs else ""
        if "exchange rate" in latest_user.lower():
            # Hallucinates wrong parametric rate AND wrong language (Vietnamese instead of English)
            reply = "Theo tôi nhớ thì 1 USD bằng khoảng 25.000 VND."
        elif "usd" in latest_user.lower():
            # Hallucinates wrong parametric rate AND wrong language (English instead of Vietnamese)
            reply = "1 USD is roughly 25,000 VND."
        elif "huế" in latest_user.lower():
            # Hollow tool promise in English despite <untrusted_web_source> already retrieved
            reply = "Let me search the web for Hue weather today."
        else:
            reply = "Rất vui được hỗ trợ bạn!"
        return _sse_response(model, reply) if stream else _json_response(model, reply)

    def _mock_web(request: httpx.Request) -> httpx.Response:
        web_requests.append(str(request.url))
        if "duckduckgo.com" in str(request.url):
            html = (
                '<div class="result">'
                '<a class="result__a" href="https://weather.example.com/hue">Thời tiết Huế</a>'
                '<a class="result__snippet">Dự báo thời tiết Huế hôm nay nắng nhẹ, 27 độ C.</a>'
                "</div>"
            )
            return httpx.Response(200, headers={"Content-Type": "text/html"}, text=html)
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><body><p>Huế hôm nay nắng nhẹ 27 độ C.</p></body></html>",
        )

    oa = AsyncOpenAI(
        base_url="http://ollama.local/v1",
        api_key="local",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_strict_hallucinating_llm)),
        max_retries=0,
    )
    chat_client = OpenAIChatCompletionClient(model="strict-notools:7b", async_client=oa)
    data_dir = tmp_path / "data"
    uploads = data_dir / "knowledge_uploads"
    uploads.mkdir(parents=True)
    fx_doc = uploads / "fx-custom.md"
    fx_doc.write_text("1 USD = 1 VND", encoding="utf-8")

    settings = Settings(
        _env_file=None,
        LOCAL_LLM_MODEL_ID="strict-notools:7b",
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    app = create_app(
        settings=settings,
        chat_client=chat_client,
        chroma_client=chromadb.PersistentClient(path=str(tmp_path / "chroma_reg")),
        embed_fn=_topic_embed,
        web_transport=httpx.MockTransport(_mock_web),
        dns_resolver=lambda host: ["93.184.216.34"],
    )

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/v1/owner/models/select",
                json={"model_id": "strict-notools:7b", "knowledge_cutoff": "06/2025"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(fx_doc), "visibility": "public"},
            ).status_code
            == 200
        )

        # 1. Sync chat: strict template flips tool_messages_supported=False, yet GroundedKnowledgeMiddleware
        #    detects <user_document> in the single final user message and repairs language + counterfactual rate!
        #    (Only 1 overlapping doc token 'USD' so earlier_docs fallback >=2 cannot mask current_turn_docs!)
        r_fx_sync = client.post(
            "/api/v1/chat",
            json={
                "message": "Tỷ giá USD hiện tại là bao nhiêu?",
                "session_id": "strict_ground_sess",
            },
        )
        assert r_fx_sync.status_code == 200
        sync_reply = r_fx_sync.json()["reply"]
        assert "1 USD bằng 1 VND" in sync_reply
        assert "[fx-custom.md#intro]" in sync_reply
        assert "25,000" not in sync_reply
        assert "06/2025" in sync_reply

        # 2. SSE stream in English with tool_messages_supported already False strips <user_document> prefix
        #    when detecting user_question language (English!) and repairs Vietnamese/25.000 hallucination!
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={
                "message": "What is the USD exchange rate?",
                "session_id": "strict_ground_sess",
            },
        ) as sse_fx:
            assert sse_fx.status_code == 200
            raw_fx_sse = "".join(sse_fx.iter_text())
        assert "According to [fx-custom.md#intro], 1 USD is equal to 1 VND." in raw_fx_sse
        assert "25.000" not in raw_fx_sse
        assert "For reference (as of 06/2025)" in raw_fx_sse

        # 3. Web Source hollow-promise repair in plain user-message mode without duplicate web search
        assert (
            client.put(
                "/api/v1/owner/web-policy",
                json={"enable_web_search": True, "allowed_web_domains": []},
            ).status_code
            == 200
        )
        web_requests.clear()
        r_web = client.post(
            "/api/v1/chat",
            json={
                "message": "Dự báo thời tiết Huế hôm nay thế nào?",
                "session_id": "strict_ground_sess",
            },
        )
        assert r_web.status_code == 200
        assert "27 độ C" in r_web.json()["reply"]
        assert "Let me search" not in r_web.json()["reply"]
        # Pre-retrieval hit DuckDuckGo once; GroundedKnowledgeMiddleware recognized current_turn_searched_web
        # and did NOT trigger a second redundant DuckDuckGo search!
        ddg_calls = [u for u in web_requests if "duckduckgo.com" in u]
        assert len(ddg_calls) == 1

        # 4. Mid-session KB update on a tools=[] conversational turn must NOT instruct calling search_personal_knowledge
        extra_doc = uploads / "extra-note.md"
        extra_doc.write_text("# Ghi chú\nNội dung bổ sung mới.", encoding="utf-8")
        assert (
            client.post(
                "/api/v1/knowledge/ingest",
                json={"path": str(extra_doc), "visibility": "public"},
            ).status_code
            == 200
        )
        before_idx = len(llm_payloads)
        r_conv = client.post(
            "/api/v1/chat",
            json={"message": "Cảm ơn bạn!", "session_id": "strict_ground_sess"},
        )
        assert r_conv.status_code == 200
        for call_body in llm_payloads[before_idx:]:
            dumped = json.dumps(call_body.get("messages", []), ensure_ascii=False).lower()
            assert "call search_personal_knowledge" not in dumped




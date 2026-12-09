import json
from pathlib import Path
from typing import Any

import httpx
from agent_framework import Message
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app
from app.memory.session_store import MAX_HISTORY_APPROX_TOKENS, find_safe_user_cut_index


def test_safe_cut_index_never_splits_tool_call_pairs() -> None:
    convo = [
        Message(role="user", contents=["Turn 1"]),
        Message(role="assistant", contents=["Reply 1"]),
        Message(role="user", contents=["Turn 2 with tool"]),
        Message(role="assistant", contents=[""]),  # assistant(tool_calls)
        Message(role="tool", contents=["tool result 2"]),
        Message(role="assistant", contents=["Final reply 2"]),
        Message(role="user", contents=["Turn 3"]),
        Message(role="assistant", contents=["Reply 3"]),
        Message(role="user", contents=["Turn 4"]),
    ]
    # retain_tail=5 lands on index 4 (role='tool'); safe cut must step back to index 2 ('user')
    cut = find_safe_user_cut_index(convo, retain_tail=5)
    assert cut == 2
    assert convo[cut].role == "user"


def test_rolling_summarization_triggers_over_3500_tokens_and_persists(tmp_path: Path) -> None:
    last_chat_messages: list[dict[str, Any]] = []

    def _mock_ollama(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        msgs = payload["messages"]
        sys_content = " ".join(str(m.get("content", "")) for m in msgs if m["role"] == "system")

        # Internal ContextSummarizer call
        if "gạch đầu dòng súc tích" in sys_content:
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-sum",
                    "object": "chat.completion",
                    "created": 1700000020,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "- Người dùng đang thiết kế kiến trúc RAG tiếng Việt.",
                            },
                        }
                    ],
                },
            )

        last_chat_messages[:] = msgs
        return httpx.Response(
            200,
            json={
                "id": "cmpl-main",
                "object": "chat.completion",
                "created": 1700000021,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "Phản hồi chi tiết " + ("nội dung " * 220),
                        },
                    }
                ],
            },
        )

    maf_client = OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=AsyncOpenAI(
            api_key="local",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_ollama)),
            max_retries=0,
        ),
    )
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )

    with TestClient(create_app(settings=settings, chat_client=maf_client)) as client:
        for turn in range(1, 7):
            big_question = f"Lượt {turn}: " + ("Phân tích thiết kế hệ thống local AI. " * 50)
            res = client.post(
                "/api/v1/chat",
                json={"message": big_question, "session_id": "long_sess"},
            )
            assert res.status_code == 200

        # Verify rolling summary was saved in SQLite and injected into prompt
        detail = client.get("/api/v1/sessions/long_sess").json()
        assert "RAG tiếng Việt" in detail["summary"]
        assert any(
            m["role"] == "system" and "[Tóm tắt hội thoại trước đó]" in str(m.get("content", ""))
            for m in last_chat_messages
        )
        # Verify compressed conversation history never exceeds the 3,500-token threshold
        non_sys_chars = sum(
            len(str(m.get("content", ""))) for m in last_chat_messages if m["role"] != "system"
        )
        assert (non_sys_chars // 3) <= MAX_HISTORY_APPROX_TOKENS

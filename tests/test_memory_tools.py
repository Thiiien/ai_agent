import json
from pathlib import Path
from typing import Any

import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app


def _make_client(handler: Any) -> OpenAIChatCompletionClient:
    return OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=AsyncOpenAI(
            api_key="local",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            max_retries=0,
        ),
    )


def test_cross_session_memory_and_profile_injection_per_user(tmp_path: Path) -> None:
    captured_system_prompts: list[str] = []
    captured_tool_results: list[str] = []

    def _mock_ollama(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        msgs = payload["messages"]
        sys_texts = [str(m.get("content", "")) for m in msgs if m["role"] == "system"]
        captured_system_prompts[:] = sys_texts
        last = msgs[-1]

        if last["role"] == "tool":
            captured_tool_results.extend(
                str(m.get("content", "")) for m in msgs if m["role"] == "tool"
            )
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-done",
                    "object": "chat.completion",
                    "created": 1700000010,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": "Đã xử lý trí nhớ."},
                        }
                    ],
                },
            )

        prompt = str(last.get("content", ""))
        if "Hãy nhớ" in prompt:
            tc = {
                "id": "call_rem",
                "type": "function",
                "function": {
                    "name": "remember_user_fact",
                    "arguments": json.dumps(
                        {
                            "category": "tech_stack",
                            "fact": "Thích FastAPI và Python 3.13 trên Windows",
                        }
                    ),
                },
            }
        else:
            tc = {
                "id": "call_rec",
                "type": "function",
                "function": {
                    "name": "recall_user_facts",
                    "arguments": json.dumps({"query": "FastAPI Windows"}),
                },
            }
        return httpx.Response(
            200,
            json={
                "id": "cmpl-tc",
                "object": "chat.completion",
                "created": 1700000009,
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

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}

    with TestClient(create_app(settings=settings, chat_client=_make_client(_mock_ollama))) as client:
        # Owner sets core profile and stores fact in session_A
        client.post(
            "/api/v1/memory",
            headers=owner_hdr,
            json={"profile": "Senior Backend Engineer, làm việc trên Windows."},
        )
        r_a = client.post(
            "/api/v1/chat",
            headers=owner_hdr,
            json={"message": "Hãy nhớ tôi thích FastAPI", "session_id": "session_A"},
        )
        assert r_a.status_code == 200

        # Brand new session_B for Owner gets Profile injected + recalls fact from session_A
        captured_tool_results.clear()
        r_b = client.post(
            "/api/v1/chat",
            headers=owner_hdr,
            json={"message": "Gợi ý cấu trúc project mới", "session_id": "session_B"},
        )
        assert r_b.status_code == 200
        assert any("Senior Backend Engineer" in s for s in captured_system_prompts)
        assert any("FastAPI và Python 3.13" in out for out in captured_tool_results)

        # Alice in session_C sees NEITHER Owner's Profile NOR Owner's facts
        captured_tool_results.clear()
        r_c = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={"message": "Gợi ý cấu trúc project mới", "session_id": "session_C"},
        )
        assert r_c.status_code == 200
        assert not any("Senior Backend Engineer" in s for s in captured_system_prompts)
        assert any("Chưa có ký ức" in out for out in captured_tool_results)

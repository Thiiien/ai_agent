import json
from pathlib import Path

import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app


def test_tool_self_healing_allows_1_retry_then_halts_on_final(tmp_path: Path) -> None:
    tool_results_seen: list[str] = []
    call_round = 0

    def _mock_ollama(request: httpx.Request) -> httpx.Response:
        nonlocal call_round
        call_round += 1
        payload = json.loads(request.content.decode("utf-8"))
        msgs = payload["messages"]
        tool_msgs = [str(m.get("content", "")) for m in msgs if m["role"] == "tool"]
        tool_results_seen[:] = tool_msgs

        # Model stubbornly fails 3 times in a row reading a missing file, then stops
        if call_round <= 3:
            return httpx.Response(
                200,
                json={
                    "id": f"cmpl-{call_round}",
                    "object": "chat.completion",
                    "created": 1700000200 + call_round,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": f"call_missing_{call_round}",
                                        "type": "function",
                                        "function": {
                                            "name": "read_sandbox_file",
                                            "arguments": json.dumps({"path": "nonexistent.md"}),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )

        return httpx.Response(
            200,
            json={
                "id": "cmpl-stop",
                "object": "chat.completion",
                "created": 1700000210,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "Tệp nonexistent.md không tồn tại trong sandbox của bạn.",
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
        resp = client.post(
            "/api/v1/chat",
            json={"message": "Đọc tệp nonexistent.md", "session_id": "heal_1"},
        )
        assert resp.status_code == 200
        # 1st attempt: retry guidance; 2nd attempt (1st retry): Final stop; 3rd attempt: short-circuited Final
        assert len(tool_results_seen) == 3
        assert "thử lại đúng 1 lần" in tool_results_seen[0]
        assert "ToolError (Final):" in tool_results_seen[1]
        assert "vượt quá giới hạn 1 lần thử lại" in tool_results_seen[2]

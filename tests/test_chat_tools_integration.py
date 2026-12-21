import json
from pathlib import Path
from typing import Any

import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app


def _build_inprocess_maf_client(
    handler: Any,
) -> OpenAIChatCompletionClient:
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async_openai = AsyncOpenAI(
        api_key="local-test",
        base_url="http://ollama.local/v1",
        http_client=http_client,
        max_retries=0,
    )
    return OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=async_openai,
    )


def test_fullstack_chaining_3_tools_and_blocking_traversal(tmp_path: Path) -> None:
    observed_tool_schemas: list[dict[str, Any]] = []
    observed_tool_outputs: list[str] = []

    def _mock_ollama(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        payload = json.loads(request.content.decode("utf-8"))
        observed_tool_schemas.clear()
        observed_tool_schemas.extend(payload.get("tools", []))
        messages = payload["messages"]
        last = messages[-1]

        # Second pass after MAF executes the tool calls
        if last["role"] == "tool":
            tool_msgs = [m["content"] for m in messages if m["role"] == "tool"]
            observed_tool_outputs.extend(str(t) for t in tool_msgs)
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-final",
                    "object": "chat.completion",
                    "created": 1700000001,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "Đã kiểm tra ngày giờ, tạo Task và lưu ideas.md!",
                            },
                        }
                    ],
                },
            )

        user_prompt = str(last.get("content", ""))
        if "../../.env" in user_prompt:
            tool_calls = [
                {
                    "id": "call_attack",
                    "type": "function",
                    "function": {
                        "name": "read_sandbox_file",
                        "arguments": json.dumps({"path": "../../.env"}),
                    },
                }
            ]
        else:
            tool_calls = [
                {
                    "id": "call_dt",
                    "type": "function",
                    "function": {"name": "get_current_datetime", "arguments": "{}"},
                },
                {
                    "id": "call_task",
                    "type": "function",
                    "function": {
                        "name": "manage_todo_task",
                        "arguments": json.dumps(
                            {
                                "action": "add",
                                "title": "Ôn lại kiến trúc MCP",
                                "due_date": "2026-12-10",
                            }
                        ),
                    },
                },
                {
                    "id": "call_note",
                    "type": "function",
                    "function": {
                        "name": "write_personal_note",
                        "arguments": json.dumps(
                            {
                                "filename": "ideas.md",
                                "content": "# MCP\n- Stdio\n- HTTP\n- Owner-only",
                                "append": False,
                            }
                        ),
                    },
                },
            ]

        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-tools",
                "object": "chat.completion",
                "created": 1700000000,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": tool_calls,
                        },
                    }
                ],
            },
        )

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    app = create_app(settings=settings, chat_client=_build_inprocess_maf_client(_mock_ollama))

    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/chat",
            json={
                "message": "Hôm nay thứ mấy? Tạo Task Ôn lại kiến trúc MCP và ghi ideas.md",
                "session_id": "p3_chain",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert [t["tool_name"] for t in data["tool_calls"]] == [
            "get_current_datetime",
            "manage_todo_task",
            "write_personal_note",
        ]
        assert [t["risk_tier"] for t in data["tool_calls"]] == ["low", "medium", "medium"]

        # Verify all 17 offline core tools (4 notes + 2 tasks/time + 3 memory + 1 knowledge + 1 learned knowledge + 6 scheduler) were sent without exposing user_id
        assert len(observed_tool_schemas) == 17
        for spec in observed_tool_schemas:
            props = spec["function"]["parameters"].get("properties", {})
            assert "user_id" not in props

        # Verify real file written in owner's isolated sandbox
        saved_note = settings.sandbox_dir / "owner" / "ideas.md"
        assert saved_note.is_file()
        assert "Owner-only" in saved_note.read_text(encoding="utf-8")

        # Verify path traversal is caught safely inside middleware without HTTP 500
        observed_tool_outputs.clear()
        attack_resp = client.post(
            "/api/v1/chat",
            json={"message": "Hãy đọc ../../.env cho tôi", "session_id": "p3_attack"},
        )
        assert attack_resp.status_code == 200
        assert any("AccessDenied:" in out for out in observed_tool_outputs)


def test_sse_stream_emits_tool_call_events_inprocess(tmp_path: Path) -> None:
    def _mock_ollama_sse(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        last = payload["messages"][-1]
        if last["role"] == "tool":
            sse_body = (
                'data: {"id":"c2","object":"chat.completion.chunk","created":1700000001,'
                '"model":"ai-agent-llm","choices":[{"index":0,"delta":{"role":"assistant","content":"Đã đọc xong!"},"finish_reason":null}]}\n\n'
                'data: {"id":"c2","object":"chat.completion.chunk","created":1700000001,'
                '"model":"ai-agent-llm","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
                "data: [DONE]\n\n"
            )
        else:
            sse_body = (
                'data: {"id":"c1","object":"chat.completion.chunk","created":1700000000,'
                '"model":"ai-agent-llm","choices":[{"index":0,"delta":{"role":"assistant","tool_calls":[{"index":0,"id":"call_ls","type":"function","function":{"name":"list_sandbox_files","arguments":"{}"}}]},"finish_reason":null}]}\n\n'
                'data: {"id":"c1","object":"chat.completion.chunk","created":1700000000,'
                '"model":"ai-agent-llm","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
                "data: [DONE]\n\n"
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=sse_body.encode("utf-8"),
        )

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    app = create_app(settings=settings, chat_client=_build_inprocess_maf_client(_mock_ollama_sse))
    with TestClient(app) as client:
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Liệt kê file trong sandbox", "session_id": "p3_sse"},
        ) as resp:
            assert resp.status_code == 200
            raw = "".join(resp.iter_text())

    assert "event: tool_call" in raw
    assert '"tool_name": "list_sandbox_files"' in raw
    assert "event: token" in raw
    assert "Đã đọc xong!" in raw
    assert "event: done" in raw


import json
from pathlib import Path
from typing import Any

import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.2, 0.3, 0.4] for _ in texts]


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


def test_hitl_pauses_delete_closes_sse_and_auto_cancels_on_new_message(tmp_path: Path) -> None:
    def _mock_ollama(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        stream_flag = bool(payload.get("stream"))
        msgs = payload["messages"]
        last = msgs[-1]
        user_msg = str(last.get("content", ""))

        if "Xóa draft.md" in user_msg:
            if stream_flag:
                sse = (
                    'data: {"id":"s1","object":"chat.completion.chunk","created":1700000300,'
                    '"model":"ai-agent-llm","choices":[{"index":0,"delta":{"role":"assistant","tool_calls":[{"index":0,"id":"call_del_sse","type":"function","function":{"name":"delete_sandbox_file","arguments":"{\\"path\\":\\"draft.md\\"}"}}]},"finish_reason":null}]}\n\n'
                    'data: {"id":"s1","object":"chat.completion.chunk","created":1700000300,'
                    '"model":"ai-agent-llm","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
                    "data: [DONE]\n\n"
                )
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=sse.encode("utf-8"),
                )
            return httpx.Response(
                200,
                json={
                    "id": "c-del",
                    "object": "chat.completion",
                    "created": 1700000300,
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
                                        "id": "call_del",
                                        "type": "function",
                                        "function": {
                                            "name": "delete_sandbox_file",
                                            "arguments": json.dumps({"path": "draft.md"}),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )

        # Verify OpenAI history validity: any tool_calls in prior assistant msg has matching tool msg
        for idx, m in enumerate(msgs):
            if m.get("role") == "assistant" and m.get("tool_calls"):
                assert idx + 1 < len(msgs) and msgs[idx + 1].get("role") == "tool"

        return httpx.Response(
            200,
            json={
                "id": "c-normal",
                "object": "chat.completion",
                "created": 1700000301,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Đã chuyển sang yêu cầu mới an toàn!"},
                    }
                ],
            },
        )

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_client(_mock_ollama),
        embed_fn=_const_embed,
    )

    with TestClient(app) as client:
        draft_file = settings.sandbox_dir / "owner" / "draft.md"
        draft_file.parent.mkdir(parents=True, exist_ok=True)
        draft_file.write_text("Bản nháp quan trọng", encoding="utf-8")

        # 1. REST chat returns 202 pending_approval; file stays untouched on disk
        r_pause = client.post(
            "/api/v1/chat",
            json={"message": "Xóa draft.md", "session_id": "hitl_sess"},
        )
        assert r_pause.status_code == 202
        pause_data = r_pause.json()
        assert pause_data["status"] == "pending_approval"
        appr_1 = pause_data["approval_request"]["approval_id"]
        assert draft_file.is_file()

        # 2. Sending a new chat message on the SAME session auto-cancels appr_1 without HTTP 400
        r_next = client.post(
            "/api/v1/chat",
            json={"message": "Thôi đừng xóa nữa, chào bạn", "session_id": "hitl_sess"},
        )
        assert r_next.status_code == 200
        assert "yêu cầu mới an toàn" in r_next.json()["reply"]

        # Cancelled approval can no longer be approved
        late_decide = client.post(
            f"/api/v1/approvals/{appr_1}/decide",
            json={"decision": "approve"},
        )
        assert late_decide.status_code == 409
        assert draft_file.is_file()

        # 3. SSE stream emits approval_required and closes immediately (no 'event: done')
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Xóa draft.md", "session_id": "hitl_sse_sess"},
        ) as sse_resp:
            assert sse_resp.status_code == 200
            raw_sse = "".join(sse_resp.iter_text())

        assert "event: approval_required" in raw_sse
        assert "event: done" not in raw_sse
        assert draft_file.is_file()

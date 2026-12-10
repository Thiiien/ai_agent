import json
from pathlib import Path

import chromadb
import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.5, 0.5, 0.5] for _ in texts]


def test_sandbox_note_auto_syncs_into_rag_and_returns_citations(tmp_path: Path) -> None:
    def _mock_ollama(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        msgs = payload["messages"]
        last = msgs[-1]

        if last["role"] == "tool":
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-end",
                    "object": "chat.completion",
                    "created": 1700000101,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "Đã hoàn tất thao tác trên kho tri thức [api-ideas.md#kiến-trúc].",
                            },
                        }
                    ],
                },
            )

        user_msg = str(last.get("content", ""))
        if user_msg.startswith("[Hệ thống: Yêu cầu phê duyệt"):
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-appr",
                    "object": "chat.completion",
                    "created": 1700000102,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": "Đã xóa tệp theo phê duyệt."},
                        }
                    ],
                },
            )
        if "Ghi chú" in user_msg:
            tc = {
                "id": "call_w",
                "type": "function",
                "function": {
                    "name": "write_personal_note",
                    "arguments": json.dumps(
                        {
                            "filename": "api-ideas.md",
                            "content": "# Kiến trúc\nÝ tưởng khóa TOKEN_ROTATE_24H.",
                            "append": False,
                        }
                    ),
                },
            }
        elif "Xóa" in user_msg:
            tc = {
                "id": "call_d",
                "type": "function",
                "function": {
                    "name": "delete_sandbox_file",
                    "arguments": json.dumps({"path": "api-ideas.md"}),
                },
            }
        else:
            tc = {
                "id": "call_s",
                "type": "function",
                "function": {
                    "name": "search_personal_knowledge",
                    "arguments": json.dumps({"query": "TOKEN_ROTATE_24H", "top_k": 4}),
                },
            }

        return httpx.Response(
            200,
            json={
                "id": "cmpl-tc",
                "object": "chat.completion",
                "created": 1700000100,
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
    maf_client = OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=AsyncOpenAI(
            api_key="local",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_ollama)),
            max_retries=0,
        ),
    )
    app = create_app(
        settings=settings,
        chat_client=maf_client,
        embed_fn=_const_embed,
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}

    with TestClient(app) as client:
        # 1. Owner writes note -> auto-indexed as private
        w_resp = client.post(
            "/api/v1/chat",
            headers=owner_hdr,
            json={"message": "Ghi chú ý tưởng API"},
        )
        assert w_resp.status_code == 200

        # 2. Owner searches in a new session -> hits note + populates ChatResponse.citations
        s_resp = client.post(
            "/api/v1/chat",
            headers=owner_hdr,
            json={"message": "Tìm lại ý tưởng API tuần trước"},
        )
        assert s_resp.status_code == 200
        citations = s_resp.json()["citations"]
        assert len(citations) == 1
        assert citations[0]["source"] == "api-ideas.md"

        # 3. Alice searches same keyword -> 0 citations (Owner's Sandbox Note is private!)
        alice_s = client.post(
            "/api/v1/chat",
            headers=alice_hdr,
            json={"message": "Tìm lại ý tưởng API"},
        )
        assert alice_s.status_code == 200
        assert alice_s.json()["citations"] == []

        # 4. Owner deletes note (gated by Phase 7 HITL -> approve) -> automatically purged from Knowledge Base
        del_req = client.post(
            "/api/v1/chat",
            headers=owner_hdr,
            json={"message": "Xóa ghi chú"},
        )
        assert del_req.status_code == 202
        appr_id = del_req.json()["approval_request"]["approval_id"]
        dec = client.post(
            f"/api/v1/approvals/{appr_id}/decide",
            headers=owner_hdr,
            json={"decision": "approve"},
        )
        assert dec.status_code == 200
        after_del = client.post(
            "/api/v1/chat",
            headers=owner_hdr,
            json={"message": "Tìm lại ý tưởng API"},
        )
        assert after_del.json()["citations"] == []

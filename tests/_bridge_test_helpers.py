from __future__ import annotations

import ast
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient


class LateBoundTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.target: httpx.AsyncBaseTransport | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        assert self.target is not None, "LateBoundTransport target not bound"
        return await self.target.handle_async_request(request)


def assert_zero_core_imports_in_bridges(repo_root: Path) -> None:
    bridges_dir = repo_root / "bridges"
    py_files = sorted(bridges_dir.rglob("*.py"))
    assert len(py_files) >= 5
    forbidden_roots = {"app", "aegis_companion", "ui"}
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top not in forbidden_roots, f"Forbidden import '{alias.name}' in {py_file}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                assert top not in forbidden_roots, f"Forbidden import from '{node.module}' in {py_file}"


def collect_trailing_tool_output(messages: Sequence[dict[str, Any]]) -> str:
    trailing: list[str] = []
    for msg in reversed(messages):
        if msg.get("role") == "tool":
            trailing.append(str(msg.get("content") or ""))
        else:
            break
    return "\n".join(reversed(trailing))


def chat_completion_response(content: str, *, cmpl_id: str = "cmpl-test") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": cmpl_id,
            "object": "chat.completion",
            "created": 1700010001,
            "model": "ai-agent-llm",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ],
        },
    )


def tool_calls_response(
    tool_calls: list[dict[str, Any]],
    *,
    cmpl_id: str = "cmpl-tools",
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": cmpl_id,
            "object": "chat.completion",
            "created": 1700010000,
            "model": "ai-agent-llm",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "content": None, "tool_calls": tool_calls},
                }
            ],
        },
    )


def make_tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def build_test_core_app(
    tmp_path: Path,
    *,
    bridge_transport: httpx.AsyncBaseTransport,
    api_tokens: str = "tok_owner:owner,tok_alice:alice,tok_bob:bob",
    llm_handler: Callable[[httpx.Request], httpx.Response] | None = None,
) -> FastAPI:
    from agent_framework.openai import OpenAIChatCompletionClient
    from openai import AsyncOpenAI

    from app.core.config import Settings
    from app.main import create_app

    async def _const_embed(texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in texts]

    handler = llm_handler or (lambda _req: httpx.Response(200, json={}))
    maf_client = OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=AsyncOpenAI(
            api_key="local",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            max_retries=0,
        ),
    )
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        API_TOKENS=api_tokens,
    )
    return create_app(
        settings=settings,
        chat_client=maf_client,
        embed_fn=_const_embed,
        bridge_transport=bridge_transport,
    )


def register_test_companion_devices(
    client: TestClient,
    registrations: Sequence[tuple[dict[str, str], str, str]],
) -> None:
    for headers, device_id, device_name in registrations:
        resp = client.post(
            "/api/v1/companion/devices/register",
            headers=headers,
            json={
                "device_id": device_id,
                "device_name": device_name,
                "platform": "android",
                "capabilities": ["notifications.read"],
            },
        )
        assert resp.status_code == 200

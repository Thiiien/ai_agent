import json

import httpx
import pytest

from app.core.config import Settings
from app.core.llm_client import (
    build_local_chat_client,
    check_local_llm_health,
    embed_texts,
    warmup_ollama_models,
)


async def test_healthcheck_reports_models_ready() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "ai-agent-llm:latest"},
                    {"id": "bge-m3:latest"},
                ]
            },
        )

    settings = Settings(_env_file=None)
    status = await check_local_llm_health(settings, transport=httpx.MockTransport(handler))
    assert status["reachable"] is True
    assert status["chat_model_ready"] is True
    assert status["embedding_model_ready"] is True
    assert status["error"] is None


async def test_healthcheck_handles_unreachable_server() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    settings = Settings(_env_file=None)
    status = await check_local_llm_health(settings, transport=httpx.MockTransport(handler))
    assert status["reachable"] is False
    assert status["chat_model_ready"] is False
    assert "Connection refused" in status["error"]


async def test_embed_texts_preserves_input_order() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        payload = json.loads(request.content.decode("utf-8"))
        assert payload == {"model": "bge-m3", "input": ["câu 1", "câu 2"]}
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.4, 0.5, 0.6]},
                    {"index": 0, "embedding": [0.1, 0.2, 0.3]},
                ]
            },
        )

    settings = Settings(_env_file=None)
    assert await embed_texts([], settings) == []
    vectors = await embed_texts(
        ["câu 1", "câu 2"],
        settings,
        transport=httpx.MockTransport(handler),
    )
    assert vectors == [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]


def test_build_local_chat_client_returns_maf_client() -> None:
    settings = Settings(_env_file=None)
    client = build_local_chat_client(settings)
    agent = client.as_agent(name="PersonalAssistant", instructions="Xin chào.")
    assert agent.name == "PersonalAssistant"


async def test_warmup_ollama_models_preloads_only_chat_model() -> None:
    called_paths: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_paths.append((request.url.path, json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"done": True})

    settings = Settings(_env_file=None)
    await warmup_ollama_models(settings, transport=httpx.MockTransport(handler))
    assert called_paths == [
        (
            "/api/generate",
            {"model": "ai-agent-llm", "prompt": "", "keep_alive": "30m"},
        )
    ]

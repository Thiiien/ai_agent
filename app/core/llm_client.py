from __future__ import annotations

import time
from typing import Any

import httpx
from agent_framework.openai import OpenAIChatCompletionClient

from app.core.config import Settings


def build_local_chat_client(settings: Settings) -> OpenAIChatCompletionClient:
    """Create a MAF Chat Completions client pointing to the local /v1 server."""
    return OpenAIChatCompletionClient(
        base_url=settings.local_llm_base_url,
        api_key=settings.local_llm_api_key,
        model=settings.local_llm_model_id,
    )


def _is_model_listed(target: str, available: list[str]) -> bool:
    if target in available or f"{target}:latest" in available:
        return True
    if ":" not in target:
        return any(m.split(":", 1)[0] == target for m in available)
    return False


async def check_local_llm_health(
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    url = f"{settings.local_llm_base_url.rstrip('/')}/models"
    headers = {"Authorization": f"Bearer {settings.local_llm_api_key}"}
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=5.0, transport=transport) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        return {
            "reachable": False,
            "configured_model": settings.local_llm_model_id,
            "embedding_model": settings.local_embedding_model_id,
            "available_models": [],
            "chat_model_ready": False,
            "embedding_model_ready": False,
            "error": str(exc),
        }

    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    models = [str(m.get("id")) for m in payload.get("data", []) if m.get("id")]
    return {
        "reachable": True,
        "latency_ms": latency_ms,
        "configured_model": settings.local_llm_model_id,
        "embedding_model": settings.local_embedding_model_id,
        "available_models": models,
        "chat_model_ready": _is_model_listed(settings.local_llm_model_id, models),
        "embedding_model_ready": _is_model_listed(settings.local_embedding_model_id, models),
        "error": None,
    }


async def embed_texts(
    texts: list[str],
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[list[float]]:
    if not texts:
        return []
    url = f"{settings.local_llm_base_url.rstrip('/')}/embeddings"
    headers = {"Authorization": f"Bearer {settings.local_llm_api_key}"}
    body = {
        "model": settings.local_embedding_model_id,
        "input": texts,
    }
    async with httpx.AsyncClient(
        timeout=settings.local_llm_timeout_seconds,
        transport=transport,
    ) as client:
        resp = await client.post(url, headers=headers, json=body)
        resp.raise_for_status()
        items = sorted(resp.json().get("data", []), key=lambda item: item.get("index", 0))
        if len(items) != len(texts):
            raise ValueError(f"Expected {len(texts)} embeddings, received {len(items)}")
        return [list(item["embedding"]) for item in items]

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


def _ollama_root_url(settings: Settings) -> str:
    base = settings.local_llm_base_url.rstrip("/")
    return base[:-3] if base.endswith("/v1") else base


async def inspect_ollama_runtime(
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    health = await check_local_llm_health(settings, transport=transport)
    root = _ollama_root_url(settings)
    installed: list[dict[str, Any]] = []
    running: list[dict[str, Any]] = []
    active_details: dict[str, Any] = {}

    if health.get("reachable"):
        async with httpx.AsyncClient(timeout=4.0, transport=transport) as client:
            try:
                tags_resp = await client.get(f"{root}/api/tags")
                if tags_resp.status_code == 200:
                    for m in tags_resp.json().get("models", []):
                        details = m.get("details") or {}
                        installed.append(
                            {
                                "name": str(m.get("name", "")),
                                "size_bytes": int(m.get("size") or 0),
                                "modified_at": str(m.get("modified_at", "")),
                                "family": str(details.get("family", "")),
                                "parameter_size": str(details.get("parameter_size", "")),
                                "quantization_level": str(details.get("quantization_level", "")),
                            }
                        )
            except (httpx.HTTPError, ValueError):
                pass

            try:
                ps_resp = await client.get(f"{root}/api/ps")
                if ps_resp.status_code == 200:
                    for m in ps_resp.json().get("models", []):
                        running.append(
                            {
                                "name": str(m.get("name", "")),
                                "size_bytes": int(m.get("size") or 0),
                                "size_vram_bytes": int(m.get("size_vram") or 0),
                                "expires_at": str(m.get("expires_at", "")),
                            }
                        )
            except (httpx.HTTPError, ValueError):
                pass

            try:
                show_resp = await client.post(
                    f"{root}/api/show",
                    json={"model": settings.local_llm_model_id},
                )
                if show_resp.status_code == 200:
                    raw_show = show_resp.json()
                    active_details = {
                        "parameters": str(raw_show.get("parameters", "")),
                        "modelfile": str(raw_show.get("modelfile", ""))[:4000],
                        "details": raw_show.get("details") or {},
                    }
            except (httpx.HTTPError, ValueError):
                pass

    if not installed and health.get("available_models"):
        installed = [
            {
                "name": str(mid),
                "size_bytes": 0,
                "modified_at": "",
                "family": "",
                "parameter_size": "",
                "quantization_level": "",
            }
            for mid in health["available_models"]
        ]

    return {
        "health": health,
        "active_chat_model": settings.local_llm_model_id,
        "locked_embedding_model": settings.local_embedding_model_id,
        "installed_models": installed,
        "running_models": running,
        "active_model_details": active_details,
    }

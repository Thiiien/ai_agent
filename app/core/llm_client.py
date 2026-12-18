from __future__ import annotations

import inspect
import ipaddress
import json
import logging
import time
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from urllib.parse import urlparse

import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from app.core.config import Settings, validate_ollama_keep_alive
from app.memory.db import connect_db, init_db, run_db

ACTIVE_CHAT_MODEL_SETTING_KEY = "active_chat_model"
EMBED_CACHE_MAX = 256
logger = logging.getLogger(__name__)
_TOOL_UNSUPPORTED_MARKERS: tuple[str, ...] = (
    "does not support tools",
    "does not support tool",
    "tools is not supported",
    "tools are not supported",
    "tool use is not supported",
    "tool calling is not supported",
    "function calling is not supported",
    "does not support function",
    "functions is not supported",
    "functions are not supported",
    "tool_calls is not supported",
    "tool_calls are not supported",
    "does not support tool_calls",
    "unrecognized request argument supplied: tools",
    "unsupported parameter: 'tools'",
    "unsupported parameter: tools",
    "--enable-auto-tool-choice",
    "--tool-call-parser",
)
_EMBED_LRU_CACHE: OrderedDict[tuple[str, str, str], list[float]] = OrderedDict()
_SHARED_HTTP_CLIENTS: dict[bool, httpx.AsyncClient] = {}


def should_trust_proxy_env(raw_url: str) -> bool:
    """Bypass system HTTP proxies for loopback, .local, single-label internal, and private LAN endpoints."""
    host = (urlparse(raw_url).hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".local"):
        return False
    try:
        addr = ipaddress.ip_address(host)
        return not (addr.is_loopback or addr.is_private or addr.is_link_local)
    except ValueError:
        return "." in host


def _effective_connect_timeout(raw_url: str, configured_seconds: float) -> float:
    # Windows resolves localhost to ::1 before 127.0.0.1; anyio happy-eyeballs staggers IPv4 by 0.25s.
    host = (urlparse(raw_url).hostname or "").strip().lower()
    if host == "localhost":
        return max(configured_seconds, 0.75)
    return configured_seconds


def is_tool_calling_unsupported_error(exc: BaseException) -> bool:
    """Detect HTTP 400 inference errors indicating the active model rejects tool/function schemas."""
    queue: list[BaseException] = [exc]
    seen: set[int] = set()
    has_http_400 = False
    text_parts: list[str] = []

    while queue:
        cur = queue.pop(0)
        if id(cur) in seen:
            continue
        seen.add(id(cur))

        code = getattr(cur, "status_code", None)
        if not isinstance(code, int):
            resp = getattr(cur, "response", None)
            code = getattr(resp, "status_code", None)
        if isinstance(code, int):
            if code != 400:
                return False
            has_http_400 = True

        text_parts.append(str(cur))
        body = getattr(cur, "body", None)
        if body is not None:
            text_parts.append(str(body))
        resp_obj = getattr(cur, "response", None)
        if resp_obj is not None:
            try:
                text_parts.append(str(resp_obj.text))
            except Exception:  # noqa: BLE001
                pass

        for nxt in (cur.__cause__, cur.__context__):
            if isinstance(nxt, BaseException) and id(nxt) not in seen:
                queue.append(nxt)
        for arg in getattr(cur, "args", ()):
            if isinstance(arg, BaseException) and id(arg) not in seen:
                queue.append(arg)

    combined = " ".join(text_parts).lower()
    if not has_http_400 and "error code: 400" not in combined and "400 bad request" not in combined:
        return False
    return any(marker in combined for marker in _TOOL_UNSUPPORTED_MARKERS)


def _get_shared_http_client(
    timeout_seconds: float = 180.0,
    *,
    trust_env: bool = False,
) -> httpx.AsyncClient:
    client = _SHARED_HTTP_CLIENTS.get(trust_env)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=timeout_seconds,
            limits=httpx.Limits(max_keepalive_connections=12, max_connections=24),
            trust_env=trust_env,
        )
        _SHARED_HTTP_CLIENTS[trust_env] = client
    return client


def validate_knowledge_cutoff(raw: str) -> str:
    clean = raw.strip()
    if len(clean) < 2 or len(clean) > 32:
        raise ValueError("knowledge_cutoff must be between 2 and 32 characters.")
    if any(ch in clean for ch in ("\r", "\n", "\t", "<", ">")) or any(ord(ch) < 32 for ch in clean):
        raise ValueError("knowledge_cutoff contains invalid control characters.")
    return clean


def get_persisted_chat_model_config_sync(db_path: Path) -> tuple[str | None, str | None]:
    if not db_path.is_file():
        return None, None
    with connect_db(db_path) as conn:
        table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='system_settings'"
        ).fetchone()
        if table_exists is None:
            return None, None
        row = conn.execute(
            "SELECT value_json FROM system_settings WHERE key = ?",
            (ACTIVE_CHAT_MODEL_SETTING_KEY,),
        ).fetchone()
        if row is None:
            return None, None
        data = json.loads(str(row["value_json"]) or "{}")
        model_id = str(data.get("model_id", "")).strip() or None
        raw_cutoff = data.get("knowledge_cutoff")
        cutoff: str | None = None
        if isinstance(raw_cutoff, str) and raw_cutoff.strip():
            try:
                cutoff = validate_knowledge_cutoff(raw_cutoff)
            except ValueError:
                cutoff = None
        return model_id, cutoff


async def save_persisted_chat_model(
    db_path: Path,
    model_id: str,
    knowledge_cutoff: str | None = None,
) -> str:
    clean = model_id.strip()
    if not clean:
        raise ValueError("model_id cannot be empty")
    clean_cutoff = (
        validate_knowledge_cutoff(knowledge_cutoff)
        if knowledge_cutoff is not None
        else None
    )
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def _write() -> None:
        init_db(db_path)
        _, existing_cutoff = get_persisted_chat_model_config_sync(db_path)
        resolved_cutoff = clean_cutoff or existing_cutoff or "10/2023"
        with connect_db(db_path) as conn:
            conn.execute(
                """
                INSERT INTO system_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (
                    ACTIVE_CHAT_MODEL_SETTING_KEY,
                    json.dumps(
                        {"model_id": clean, "knowledge_cutoff": resolved_cutoff},
                        ensure_ascii=False,
                    ),
                    now_iso,
                ),
            )

    await run_db(_write)
    return clean


async def close_chat_client(client: Any) -> None:
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        maybe_coro = close_fn()
        if inspect.isawaitable(maybe_coro):
            await maybe_coro


async def close_shared_http_client() -> None:
    for client in list(_SHARED_HTTP_CLIENTS.values()):
        if not client.is_closed:
            await client.aclose()
    _SHARED_HTTP_CLIENTS.clear()


def build_local_chat_client(settings: Settings) -> OpenAIChatCompletionClient:
    """Create a MAF Chat Completions client pointing to the local /v1 server with configured timeout."""
    oa_client = AsyncOpenAI(
        base_url=settings.local_llm_base_url,
        api_key=settings.local_llm_api_key,
        timeout=settings.local_llm_timeout_seconds,
        http_client=DefaultAsyncHttpxClient(
            timeout=settings.local_llm_timeout_seconds,
            trust_env=should_trust_proxy_env(settings.local_llm_base_url),
        ),
    )
    client = OpenAIChatCompletionClient(
        model=settings.local_llm_model_id,
        async_client=oa_client,
    )
    client._owns_client = True
    return client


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
    chat_timeout = httpx.Timeout(
        5.0,
        connect=_effective_connect_timeout(url, settings.embedding_connect_timeout_seconds),
    )
    try:
        async with httpx.AsyncClient(
            timeout=chat_timeout,
            transport=transport,
            trust_env=should_trust_proxy_env(url),
        ) as client:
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
            "error": str(exc) or exc.__class__.__name__,
        }

    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    models = [str(m.get("id")) for m in payload.get("data", []) if m.get("id")]
    embed_models = models
    emb_base = settings.effective_embedding_base_url
    if emb_base != settings.local_llm_base_url.rstrip("/"):
        try:
            emb_headers = {"Authorization": f"Bearer {settings.effective_embedding_api_key}"}
            emb_timeout = httpx.Timeout(
                5.0,
                connect=_effective_connect_timeout(
                    emb_base,
                    settings.embedding_connect_timeout_seconds,
                ),
            )
            async with httpx.AsyncClient(
                timeout=emb_timeout,
                transport=transport,
                trust_env=should_trust_proxy_env(emb_base),
            ) as client:
                emb_resp = await client.get(f"{emb_base}/models", headers=emb_headers)
                emb_resp.raise_for_status()
                embed_models = [
                    str(m.get("id")) for m in emb_resp.json().get("data", []) if m.get("id")
                ]
        except (httpx.HTTPError, ValueError):
            embed_models = []

    return {
        "reachable": True,
        "latency_ms": latency_ms,
        "configured_model": settings.local_llm_model_id,
        "embedding_model": settings.local_embedding_model_id,
        "embedding_base_url": emb_base,
        "available_models": models,
        "chat_model_ready": _is_model_listed(settings.local_llm_model_id, models),
        "embedding_model_ready": _is_model_listed(settings.local_embedding_model_id, embed_models),
        "error": None,
    }


async def embed_texts(
    texts: list[str],
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[list[float]]:
    if not texts:
        return []

    use_cache = transport is None
    base_key = settings.effective_embedding_base_url
    model_id = settings.local_embedding_model_id
    results: list[list[float] | None] = [None] * len(texts)
    missing_indices: list[int] = []
    missing_texts: list[str] = []

    if use_cache:
        for idx, raw in enumerate(texts):
            cache_key = (base_key, model_id, " ".join(raw.split()))
            cached = _EMBED_LRU_CACHE.get(cache_key)
            if cached is not None:
                _EMBED_LRU_CACHE.move_to_end(cache_key)
                results[idx] = list(cached)
            else:
                missing_indices.append(idx)
                missing_texts.append(raw)
    else:
        missing_indices = list(range(len(texts)))
        missing_texts = list(texts)

    if missing_texts:
        url = f"{base_key}/embeddings"
        headers = {"Authorization": f"Bearer {settings.effective_embedding_api_key}"}
        body = {
            "model": model_id,
            "input": missing_texts,
        }
        req_timeout = httpx.Timeout(
            settings.local_llm_timeout_seconds,
            connect=min(
                _effective_connect_timeout(url, settings.embedding_connect_timeout_seconds),
                settings.local_llm_timeout_seconds,
            ),
        )
        trust_env = should_trust_proxy_env(url)
        if transport is not None:
            async with httpx.AsyncClient(
                timeout=req_timeout,
                transport=transport,
                trust_env=trust_env,
            ) as client:
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                payload = resp.json()
        else:
            client = _get_shared_http_client(
                settings.local_llm_timeout_seconds,
                trust_env=trust_env,
            )
            resp = await client.post(
                url,
                headers=headers,
                json=body,
                timeout=req_timeout,
            )
            resp.raise_for_status()
            payload = resp.json()

        items = sorted(payload.get("data", []), key=lambda item: item.get("index", 0))
        if len(items) != len(missing_texts):
            raise ValueError(f"Expected {len(missing_texts)} embeddings, received {len(items)}")

        for orig_idx, raw_txt, item in zip(missing_indices, missing_texts, items, strict=True):
            vec = list(item["embedding"])
            results[orig_idx] = vec
            if use_cache:
                cache_key = (base_key, model_id, " ".join(raw_txt.split()))
                _EMBED_LRU_CACHE[cache_key] = vec
                _EMBED_LRU_CACHE.move_to_end(cache_key)
                while len(_EMBED_LRU_CACHE) > EMBED_CACHE_MAX:
                    _EMBED_LRU_CACHE.popitem(last=False)

    return [v for v in results if v is not None]


def _strip_v1_root(raw_url: str) -> str:
    base = raw_url.rstrip("/")
    return base[:-3] if base.endswith("/v1") else base


def _ollama_root_url(settings: Settings) -> str:
    return _strip_v1_root(settings.local_llm_base_url)


def _ollama_embedding_root_url(settings: Settings) -> str:
    return _strip_v1_root(settings.effective_embedding_base_url)


def _port_badge(root_url: str) -> str:
    parsed = urlparse(root_url)
    if parsed.port:
        return f" [:{parsed.port}]"
    return f" [{parsed.hostname}]" if parsed.hostname else ""


async def inspect_ollama_runtime(
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    health = await check_local_llm_health(settings, transport=transport)
    root = _ollama_root_url(settings)
    emb_root = _ollama_embedding_root_url(settings)
    is_split_ports = emb_root != root
    chat_badge = _port_badge(root) if is_split_ports else ""
    emb_badge = _port_badge(emb_root) if is_split_ports else ""
    installed: list[dict[str, Any]] = []
    running: list[dict[str, Any]] = []
    active_details: dict[str, Any] = {}

    if health.get("reachable"):
        async with httpx.AsyncClient(
            timeout=4.0,
            transport=transport,
            trust_env=should_trust_proxy_env(root),
        ) as client:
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
                                "name": f"{m.get('name', '')}{chat_badge}",
                                "size_bytes": int(m.get("size") or 0),
                                "size_vram_bytes": int(m.get("size_vram") or 0),
                                "expires_at": str(m.get("expires_at", "")),
                            }
                        )
            except (httpx.HTTPError, ValueError):
                pass

            if is_split_ports:
                try:
                    async with httpx.AsyncClient(
                        timeout=4.0,
                        transport=transport,
                        trust_env=should_trust_proxy_env(emb_root),
                    ) as emb_client:
                        emb_ps_resp = await emb_client.get(f"{emb_root}/api/ps")
                    if emb_ps_resp.status_code == 200:
                        for m in emb_ps_resp.json().get("models", []):
                            running.append(
                                {
                                    "name": f"{m.get('name', '')}{emb_badge}",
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


async def warmup_ollama_models(
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Best-effort Ollama keep_alive pre-load (warms both ports when split; only chat model on single port)."""
    raw_keep_alive = validate_ollama_keep_alive(settings.local_llm_keep_alive)
    # Ollama's api.Duration.UnmarshalJSON rejects "-1"/"0" as JSON strings (missing unit), requiring JSON ints.
    keep_alive: int | str = int(raw_keep_alive) if raw_keep_alive in {"-1", "0"} else raw_keep_alive
    root = _ollama_root_url(settings)
    emb_root = _ollama_embedding_root_url(settings)
    targets: list[tuple[str, str, dict[str, Any]]] = [
        (
            root,
            f"{root}/api/generate",
            {
                "model": settings.local_llm_model_id,
                "prompt": "",
                "keep_alive": keep_alive,
            },
        )
    ]
    if emb_root != root:
        targets.append(
            (
                emb_root,
                f"{emb_root}/api/embed",
                {
                    "model": settings.local_embedding_model_id,
                    "input": "warmup",
                    "keep_alive": keep_alive,
                },
            )
        )

    warmup_timeout = min(30.0, settings.local_llm_timeout_seconds)
    for base_root, url, body in targets:
        try:
            if transport is not None:
                async with httpx.AsyncClient(
                    timeout=10.0,
                    transport=transport,
                    trust_env=should_trust_proxy_env(base_root),
                ) as client:
                    resp = await client.post(url, json=body)
            else:
                client = _get_shared_http_client(
                    settings.local_llm_timeout_seconds,
                    trust_env=should_trust_proxy_env(base_root),
                )
                resp = await client.post(url, json=body, timeout=warmup_timeout)
            if resp.status_code >= 400:
                logger.warning(
                    "Ollama warmup failed for model '%s' (HTTP %s)",
                    body["model"],
                    resp.status_code,
                )
        except Exception:  # noqa: BLE001
            pass

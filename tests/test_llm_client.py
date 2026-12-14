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


async def test_split_local_embedding_base_url_and_healthcheck() -> None:
    """Verify Q3: LOCAL_EMBEDDING_BASE_URL splits /v1/embeddings & healthcheck from vLLM chat port."""
    seen_requests: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(
            (str(request.url.host), request.url.path, request.headers.get("authorization"))
        )
        if request.url.host == "vllm-chat.local" and request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "ai-agent-llm"}]})
        if request.url.host == "ollama-embed.local" and request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "bge-m3:latest"}]})
        if request.url.host == "ollama-embed.local" and request.url.path == "/v1/embeddings":
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.9, 0.1]}]})
        return httpx.Response(404)

    settings = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://vllm-chat.local:8001/v1",
        LOCAL_LLM_API_KEY="chat-secret",
        LOCAL_EMBEDDING_BASE_URL="http://ollama-embed.local:11434/v1",
        LOCAL_EMBEDDING_API_KEY="embed-secret",
    )
    transport = httpx.MockTransport(handler)

    status = await check_local_llm_health(settings, transport=transport)
    assert status["reachable"] is True
    assert status["chat_model_ready"] is True
    assert status["embedding_model_ready"] is True
    assert status["embedding_base_url"] == "http://ollama-embed.local:11434/v1"

    vecs = await embed_texts(["kiểm tra tách cổng"], settings, transport=transport)
    assert vecs == [[0.9, 0.1]]
    assert ("vllm-chat.local", "/v1/models", "Bearer chat-secret") in seen_requests
    assert ("ollama-embed.local", "/v1/models", "Bearer embed-secret") in seen_requests
    assert ("ollama-embed.local", "/v1/embeddings", "Bearer embed-secret") in seen_requests


async def test_env_wiring_uvicorn_port_llm_timeout_persisted_chat_model_and_plan_prompts(
    tmp_path,
) -> None:
    """Verify Q1+Q2: BACKEND_PORT entrypoint, LOCAL_LLM_TIMEOUT_SECONDS, SQLite persisted chat model, and dynamic PLANNER/REVIEWER prompts."""
    from fastapi.testclient import TestClient

    from app.agents.assistant import load_prompt_file
    from app.core.llm_client import get_persisted_chat_model_sync
    from app.main import build_uvicorn_run_kwargs, create_app

    # 1. BACKEND_HOST & BACKEND_PORT + reload_includes=['*.py', '.env']
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        'BACKEND_HOST="127.0.0.1"\nBACKEND_PORT=8001\nLOCAL_LLM_TIMEOUT_SECONDS=77.5\n'
        'MODEL_KNOWLEDGE_CUTOFF="08/2025"\nMAX_PLAN_STEPS=6\n',
        encoding="utf-8",
    )
    cfg = Settings(_env_file=env_file)
    uv_kwargs = build_uvicorn_run_kwargs(cfg, reload=True)
    assert uv_kwargs["host"] == "127.0.0.1"
    assert uv_kwargs["port"] == 8001
    assert uv_kwargs["reload_includes"] == ["*.py", ".env"]

    # 2. LOCAL_LLM_TIMEOUT_SECONDS wired into AsyncOpenAI chat client & clean close()
    chat_client = build_local_chat_client(cfg)
    assert chat_client.client.timeout == 77.5
    await chat_client.close()

    # 3. Dynamic MAX_PLAN_STEPS & MODEL_KNOWLEDGE_CUTOFF in PLANNER.md and REVIEWER.md
    planner_txt = load_prompt_file(
        "PLANNER.md",
        knowledge_cutoff=cfg.model_knowledge_cutoff,
        max_plan_steps=cfg.max_plan_steps,
    )
    reviewer_txt = load_prompt_file(
        "REVIEWER.md",
        knowledge_cutoff=cfg.model_knowledge_cutoff,
        max_plan_steps=cfg.max_plan_steps,
    )
    assert "tối đa 6 bước" in planner_txt and "tối đa 4 bước" not in planner_txt
    assert "08/2025" in reviewer_txt and "10/2023" not in reviewer_txt and "test.md" not in reviewer_txt

    # 4. Selecting a Chat Model on /ui/ persists in SQLite system_settings across app restarts
    s1 = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    app1 = create_app(settings=s1)
    with TestClient(app1) as c1:
        res = c1.post("/api/v1/owner/models/select", json={"model_id": "qwen2.5:14b"})
        assert res.status_code == 200
        assert res.json()["active_chat_model"] == "qwen2.5:14b"

    assert get_persisted_chat_model_sync(s1.data_dir / "ai_agent.db") == "qwen2.5:14b"

    # Simulated server restart with fresh Settings() restores 'qwen2.5:14b' from SQLite automatically
    s2 = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    app2 = create_app(settings=s2)
    with TestClient(app2) as c2:
        ov = c2.get("/api/v1/owner/overview").json()
        assert ov["active_chat_model"] == "qwen2.5:14b"


async def test_dual_port_ollama_inspect_runtime_and_warmup() -> None:
    """Verify split Ollama ports (:11434 chat + :11435 embed) merge /api/ps with port badges and warm both ports."""
    from app.core.llm_client import inspect_ollama_runtime

    warmed: list[tuple[int | None, str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        port = req.url.port
        path = req.url.path
        if path == "/v1/models" and port == 11434:
            return httpx.Response(200, json={"data": [{"id": "ai-agent-llm:latest"}]})
        if path == "/v1/models" and port == 11435:
            return httpx.Response(200, json={"data": [{"id": "bge-m3:latest"}]})
        if path == "/api/ps" and port == 11434:
            return httpx.Response(200, json={"models": [{"name": "ai-agent-llm:latest", "size": 1900000000}]})
        if path == "/api/ps" and port == 11435:
            return httpx.Response(200, json={"models": [{"name": "bge-m3:latest", "size": 1200000000}]})
        if path in ("/api/generate", "/api/embed"):
            payload = json.loads(req.content.decode("utf-8"))
            warmed.append((port, path, str(payload.get("model"))))
            return httpx.Response(200, json={"done": True})
        return httpx.Response(200, json={})

    settings = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:11434/v1",
        LOCAL_EMBEDDING_BASE_URL="http://127.0.0.1:11435/v1",
    )
    transport = httpx.MockTransport(handler)
    info = await inspect_ollama_runtime(settings, transport=transport)
    running_names = [m["name"] for m in info["running_models"]]
    assert running_names == [
        "ai-agent-llm:latest [:11434]",
        "bge-m3:latest [:11435]",
    ]

    await warmup_ollama_models(settings, transport=transport)
    assert warmed == [
        (11434, "/api/generate", "ai-agent-llm"),
        (11435, "/api/embed", "bge-m3"),
    ]




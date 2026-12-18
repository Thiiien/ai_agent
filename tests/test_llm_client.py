import json

import httpx
import pytest

from app.core.config import Settings, validate_ollama_keep_alive
from app.core.llm_client import (
    build_local_chat_client,
    check_local_llm_health,
    close_chat_client,
    embed_texts,
    should_trust_proxy_env,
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


async def test_warmup_ollama_models_preloads_only_chat_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LOCAL_LLM_KEEP_ALIVE", raising=False)
    called_paths: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_paths.append((request.url.path, json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"done": True})

    settings = Settings(_env_file=None)
    assert settings.local_llm_keep_alive == "30m"
    await warmup_ollama_models(settings, transport=httpx.MockTransport(handler))
    assert called_paths == [
        (
            "/api/generate",
            {"model": "ai-agent-llm", "prompt": "", "keep_alive": "30m"},
        )
    ]
    assert type(called_paths[0][1]["keep_alive"]) is str


async def test_warmup_ollama_models_honors_custom_keep_alive_and_rejects_invalid_values() -> None:
    for configured, expected_json in (
        ("-1", -1),
        ("0", 0),
        ("15m", "15m"),
        ("1.5h", "1.5h"),
        ("-1m", "-1m"),
    ):
        called_paths: list[tuple[int | None, str, dict[str, object]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            called_paths.append(
                (request.url.port, request.url.path, json.loads(request.content.decode("utf-8")))
            )
            return httpx.Response(200, json={"done": True})

        settings = Settings(
            _env_file=None,
            LOCAL_LLM_BASE_URL="http://127.0.0.1:11434/v1",
            LOCAL_EMBEDDING_BASE_URL="http://127.0.0.1:11435/v1",
            LOCAL_LLM_KEEP_ALIVE=configured,
        )
        await warmup_ollama_models(settings, transport=httpx.MockTransport(handler))
        assert called_paths == [
            (11434, "/api/generate", {"model": "ai-agent-llm", "prompt": "", "keep_alive": expected_json}),
            (11435, "/api/embed", {"model": "bge-m3", "input": "warmup", "keep_alive": expected_json}),
        ]
        assert type(called_paths[0][2]["keep_alive"]) is type(expected_json)
        assert type(called_paths[1][2]["keep_alive"]) is type(expected_json)

    for valid in ("-1", "0", "15m", "30m", "1.5h", "0.5m", "-1m", "-5m", "2h", "600s", "500ms", " 45m "):
        assert validate_ollama_keep_alive(valid) == valid.strip()
        cfg = Settings(_env_file=None, LOCAL_LLM_KEEP_ALIVE=valid)
        assert cfg.local_llm_keep_alive == valid.strip()

    for invalid in ("", "   ", "30m\n", "forever", "30d", "-5", "-2", "10", "15min"):
        with pytest.raises(ValueError):
            validate_ollama_keep_alive(invalid)
        with pytest.raises(ValueError):
            Settings(_env_file=None, LOCAL_LLM_KEEP_ALIVE=invalid)

    mutated = Settings(_env_file=None)
    mutated.local_llm_keep_alive = "forever"
    with pytest.raises(ValueError):
        await warmup_ollama_models(mutated, transport=httpx.MockTransport(lambda _: httpx.Response(200)))


async def test_warmup_ollama_models_logs_warning_on_http_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid keep_alive"})

    settings = Settings(_env_file=None)
    with caplog.at_level("WARNING", logger="app.core.llm_client"):
        await warmup_ollama_models(settings, transport=httpx.MockTransport(handler))

    assert any("ai-agent-llm" in rec.message and "400" in rec.message for rec in caplog.records)


def test_startup_and_owner_model_switch_warmup_use_default_keep_alive(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Startup lifespan and Owner Console model switch both warm Ollama with default LOCAL_LLM_KEEP_ALIVE ('30m')."""
    monkeypatch.delenv("LOCAL_LLM_KEEP_ALIVE", raising=False)
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from fastapi.testclient import TestClient

    from app.main import create_app

    warmup_payloads: list[dict[str, object]] = []
    warmup_event = threading.Event()
    lock = threading.Lock()

    class _FakeOllamaHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/v1/models":
                body = json.dumps(
                    {"data": [{"id": "ai-agent-llm"}, {"id": "qwen2.5:3b"}, {"id": "bge-m3"}]}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            if self.path == "/api/generate":
                with lock:
                    warmup_payloads.append(json.loads(raw.decode("utf-8")))
                    warmup_event.set()
                body = b'{"done": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOllamaHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        settings = Settings(
            _env_file=None,
            LOCAL_LLM_BASE_URL=f"http://127.0.0.1:{port}/v1",
            data_dir=tmp_path / "data",
            sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        )
        app = create_app(settings=settings)
        with TestClient(app) as client:
            assert warmup_event.wait(timeout=3.0), "Startup warmup did not reach /api/generate"
            assert getattr(app.state, "warmup_task", None) is not None
            warmup_event.clear()

            res = client.post("/api/v1/owner/models/select", json={"model_id": "qwen2.5:3b"})
            assert res.status_code == 200
            assert warmup_event.wait(timeout=3.0), "Model switch warmup did not reach /api/generate"

            deadline = time.monotonic() + 2.0
            while len(warmup_payloads) < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert getattr(app.state, "warmup_task", None) is not None

        assert warmup_payloads == [
            {"model": "ai-agent-llm", "prompt": "", "keep_alive": "30m"},
            {"model": "qwen2.5:3b", "prompt": "", "keep_alive": "30m"},
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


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
    from app.core.llm_client import get_persisted_chat_model_config_sync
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

    assert get_persisted_chat_model_config_sync(s1.data_dir / "ai_agent.db")[0] == "qwen2.5:14b"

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


def test_owner_select_model_persists_knowledge_cutoff_signs_receipt_and_restores_legacy_rows(
    tmp_path,
) -> None:
    """Ticket 02 Slice 1: Unified model + knowledge_cutoff selection, validation, Receipt signing, startup restore, and legacy DB compatibility."""
    from pathlib import Path

    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.memory.db import connect_db, init_db

    # .env.example must no longer duplicate MODEL_KNOWLEDGE_CUTOFF
    env_example = (Path(__file__).resolve().parent.parent / ".env.example").read_text(
        encoding="utf-8"
    )
    assert "MODEL_KNOWLEDGE_CUTOFF" not in env_example

    data_dir = tmp_path / "data"
    s1 = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
    )
    with TestClient(create_app(settings=s1)) as c1:
        # Safe initial defaults on fresh database
        m0 = c1.get("/api/v1/owner/models").json()
        assert m0["active_chat_model"] == "ai-agent-llm"
        assert m0["model_knowledge_cutoff"] == "10/2023"

        # Validation rejects blank, 1-char, >32-char, or control-char knowledge_cutoff
        for bad_cutoff in ("", "   ", "x", "a" * 33, "06/2025\ninjected"):
            bad_res = c1.post(
                "/api/v1/owner/models/select",
                json={"model_id": "qwen3:14b", "knowledge_cutoff": bad_cutoff},
            )
            assert bad_res.status_code in (400, 422), bad_cutoff

        # Unified model + knowledge_cutoff selection in a single call
        sel = c1.post(
            "/api/v1/owner/models/select",
            json={"model_id": "qwen3:14b", "knowledge_cutoff": "06/2025"},
        )
        assert sel.status_code == 200
        sel_body = sel.json()
        assert sel_body["active_chat_model"] == "qwen3:14b"
        assert sel_body["model_knowledge_cutoff"] == "06/2025"

        # Runtime overview & models endpoints immediately reflect both values and rendered SOUL.md
        ov1 = c1.get("/api/v1/owner/overview").json()
        assert ov1["active_chat_model"] == "qwen3:14b"
        assert ov1["model_knowledge_cutoff"] == "06/2025"
        assert "06/2025" in ov1["soul_prompt"] and "10/2023" not in ov1["soul_prompt"]

        # Signed Receipt records both model and knowledge_cutoff and verifies cleanly
        from app.security.receipts import sha256_canonical

        audit = c1.get("/api/v1/audit/verify").json()
        assert audit["valid"] is True
        assert audit["verified_receipts"] >= 1
        receipts = c1.get("/api/v1/owner/receipts").json()["receipts"]
        sw_rec = next(r for r in receipts if r["tool_name"] == "switch_chat_model")
        assert sw_rec["args_hash"] == sha256_canonical(
            {
                "previous_model": "ai-agent-llm",
                "new_model": "qwen3:14b",
                "previous_knowledge_cutoff": "10/2023",
                "knowledge_cutoff": "06/2025",
            }
        )
        assert sw_rec["result_hash"] == sha256_canonical(
            {
                "active_chat_model": "qwen3:14b",
                "model_knowledge_cutoff": "06/2025",
            }
        )

        # Omitting knowledge_cutoff preserves the currently active cutoff ("06/2025")
        sel2 = c1.post(
            "/api/v1/owner/models/select",
            json={"model_id": "qwen3:32b"},
        )
        assert sel2.status_code == 200
        assert sel2.json()["active_chat_model"] == "qwen3:32b"
        assert sel2.json()["model_knowledge_cutoff"] == "06/2025"

    # Restarting a fresh app instance on the same database restores both model and knowledge_cutoff
    s2 = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
    )
    with TestClient(create_app(settings=s2)) as c2:
        ov2 = c2.get("/api/v1/owner/overview").json()
        assert ov2["active_chat_model"] == "qwen3:32b"
        assert ov2["model_knowledge_cutoff"] == "06/2025"

    # Legacy system_settings row containing only {"model_id": "..."} restores model and keeps "10/2023" cutoff
    legacy_dir = tmp_path / "legacy_data"
    legacy_dir.mkdir(parents=True)
    legacy_db = legacy_dir / "ai_agent.db"
    init_db(legacy_db)
    with connect_db(legacy_db) as conn:
        conn.execute(
            "INSERT INTO system_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("active_chat_model", json.dumps({"model_id": "legacy-qwen:7b"}), "2026-01-01T00:00:00Z"),
        )
    s_legacy = Settings(
        _env_file=None,
        LOCAL_LLM_BASE_URL="http://127.0.0.1:9/v1",
        data_dir=legacy_dir,
        sandbox_dir=legacy_dir / "workspace_sandbox",
    )
    with TestClient(create_app(settings=s_legacy)) as c_leg:
        ov_leg = c_leg.get("/api/v1/owner/overview").json()
        assert ov_leg["active_chat_model"] == "legacy-qwen:7b"
        assert ov_leg["model_knowledge_cutoff"] == "10/2023"


def test_should_trust_proxy_env_bypasses_local_and_lan_hosts() -> None:
    assert should_trust_proxy_env("http://localhost:11434/v1") is False
    assert should_trust_proxy_env("http://127.0.0.1:11435/v1") is False
    assert should_trust_proxy_env("http://[::1]:11434/v1") is False
    assert should_trust_proxy_env("http://ollama.local:11434/v1") is False
    assert should_trust_proxy_env("http://192.168.1.25:11434/v1") is False
    assert should_trust_proxy_env("http://10.0.0.12:8001") is False
    assert should_trust_proxy_env("https://api.openai.com/v1") is True


async def test_build_local_chat_client_sets_trust_env_by_host() -> None:
    local_client = build_local_chat_client(
        Settings(_env_file=None, LOCAL_LLM_BASE_URL="http://localhost:11434/v1")
    )
    remote_client = build_local_chat_client(
        Settings(_env_file=None, LOCAL_LLM_BASE_URL="https://api.openai.com/v1")
    )
    try:
        assert local_client.client._client._trust_env is False
        assert remote_client.client._client._trust_env is True
    finally:
        await close_chat_client(local_client)
        await close_chat_client(remote_client)





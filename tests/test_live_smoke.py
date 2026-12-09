from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.llm_client import build_local_chat_client, check_local_llm_health, embed_texts
from app.main import create_app


@pytest.mark.live_llm
async def test_live_ollama_chat_and_embeddings() -> None:
    settings = Settings()
    health = await check_local_llm_health(settings)
    assert health["reachable"] is True, f"Ollama unreachable: {health}"
    assert health["chat_model_ready"] is True, f"Missing {settings.local_llm_model_id}: {health}"
    assert health["embedding_model_ready"] is True, f"Missing {settings.local_embedding_model_id}: {health}"

    agent = build_local_chat_client(settings).as_agent(
        name="PersonalAssistant",
        instructions="Trả lời đúng 1 câu ngắn gọn bằng tiếng Việt.",
    )
    resp = await agent.run("Xin chào, hãy xác nhận bạn đang hoạt động cục bộ.")
    assert resp.text.strip(), "Expected non-empty reply from local LLM"

    vectors = await embed_texts(["Kiểm tra vector đa ngôn ngữ tiếng Việt"], settings)
    assert len(vectors) == 1
    assert len(vectors[0]) >= 256


@pytest.mark.live_llm
def test_live_mvp_fastapi_session_persistence(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    with TestClient(create_app(settings=settings)) as client1:
        health = client1.get("/health").json()
        assert health["status"] == "ok", f"Unhealthy MVP backend: {health}"
        r1 = client1.post(
            "/api/v1/chat",
            json={"message": "Xin chào, tôi tên là Thiên. Hãy ghi nhớ tên của tôi.", "session_id": "live_mvp_1"},
        )
        assert r1.status_code == 200

    # Simulate backend restart over the same SQLite database
    with TestClient(create_app(settings=settings)) as client2:
        r2 = client2.post(
            "/api/v1/chat",
            json={"message": "Tôi tên là gì? Trả lời ngắn gọn.", "session_id": "live_mvp_1"},
        )
        assert r2.status_code == 200
        assert "thiên" in r2.json()["reply"].lower()


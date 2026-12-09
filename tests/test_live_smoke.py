import pytest

from app.core.config import Settings
from app.core.llm_client import build_local_chat_client, check_local_llm_health, embed_texts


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

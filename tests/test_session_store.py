from pathlib import Path

import pytest
from agent_framework import BaseChatClient, ChatResponse, Message

from app.memory.db import init_db
from app.memory.session_store import SessionStore


class _EchoChatClient(BaseChatClient):
    def _inner_get_response(self, *, messages, stream, options, **kwargs):  # type: ignore[no-untyped-def]
        last_user = messages[-1].text if messages else ""

        async def _complete() -> ChatResponse:
            return ChatResponse(
                messages=[Message(role="assistant", contents=[f"Đã nhận: {last_user}"])]
            )

        return _complete()


async def test_session_roundtrip_and_user_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "ai_agent.db"
    init_db(db_path)
    store = SessionStore(db_path)
    agent = _EchoChatClient().as_agent(name="PersonalAssistant", instructions="Sys")

    loaded = await store.load_or_create("sess_owner_1", "owner", agent)
    await agent.run("Xin chào, tôi là Thiên", session=loaded.session)
    await store.save(
        session_id=loaded.session_id,
        user_id="owner",
        session=loaded.session,
        title="Giới thiệu tên",
        turn_count=1,
    )

    # Restore from SQLite and verify messages survived
    restored = await store.load_or_create("sess_owner_1", "owner", agent)
    assert restored.turn_count == 1
    detail = await store.get_for_user("sess_owner_1", "owner")
    assert detail is not None
    assert len(detail["messages"]) == 2
    assert detail["messages"][0] == {"role": "user", "text": "Xin chào, tôi là Thiên"}
    assert detail["messages"][1] == {"role": "assistant", "text": "Đã nhận: Xin chào, tôi là Thiên"}

    # Another user ('alice') cannot load, overwrite, view, or delete owner's session
    with pytest.raises(PermissionError):
        await store.load_or_create("sess_owner_1", "alice", agent)

    with pytest.raises(PermissionError):
        await store.save(
            session_id="sess_owner_1",
            user_id="alice",
            session=agent.create_session(session_id="sess_owner_1"),
            title="Chiếm phiên",
            turn_count=99,
        )

    assert await store.get_for_user("sess_owner_1", "alice") is None
    assert await store.list_for_user("alice") == []
    assert await store.delete_for_user("sess_owner_1", "alice") is False

    # Owner can delete their own session
    assert await store.delete_for_user("sess_owner_1", "owner") is True
    assert await store.get_for_user("sess_owner_1", "owner") is None

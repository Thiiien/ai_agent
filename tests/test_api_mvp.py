import json
import re
from pathlib import Path

from agent_framework import (
    BaseChatClient,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    Message,
    ResponseStream,
)
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


class _MemoryAwareFakeChatClient(BaseChatClient):
    """Deterministic local test double that echoes remembered name across turns."""

    def _build_reply(self, messages: list[Message]) -> str:
        full_history = "\n".join(m.text for m in messages if m.role == "user" and m.text)
        last_msg = messages[-1].text if messages else ""
        match = re.search(r"tên là\s+([A-Za-zÀ-ỹ]+)", full_history, flags=re.IGNORECASE)
        if "tên là gì" in last_msg.lower() and match:
            return f"Bạn tên là {match.group(1)}."
        return f"Phản hồi cho: {last_msg}"

    def _inner_get_response(self, *, messages, stream, options, **kwargs):  # type: ignore[no-untyped-def]
        reply = self._build_reply(list(messages))
        if not stream:
            async def _complete() -> ChatResponse:
                return ChatResponse(messages=[Message(role="assistant", contents=[reply])])

            return _complete()

        async def _chunks():  # type: ignore[no-untyped-def]
            midpoint = max(1, len(reply) // 2)
            yield ChatResponseUpdate(
                role="assistant", contents=[Content.from_text(reply[:midpoint])]
            )
            yield ChatResponseUpdate(
                role="assistant", contents=[Content.from_text(reply[midpoint:])]
            )

        return ResponseStream(_chunks(), finalizer=ChatResponse.from_updates)


def test_mvp_chat_persistence_across_app_restarts_and_sse(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
    )
    owner_headers = {"Authorization": "Bearer tok_owner"}
    alice_headers = {"Authorization": "Bearer tok_alice"}

    # App instance 1: owner introduces their name in session 'mvp_sess_1'
    app1 = create_app(settings=settings, chat_client=_MemoryAwareFakeChatClient())
    with TestClient(app1) as client1:
        r1 = client1.post(
            "/api/v1/chat",
            headers=owner_headers,
            json={"message": "Xin chào, tôi tên là Thiên", "session_id": "mvp_sess_1"},
        )
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["session_id"] == "mvp_sess_1"
        assert body1["status"] == "completed"

        # Reject forged user_id field in request body (extra='forbid')
        forged = client1.post(
            "/api/v1/chat",
            headers=alice_headers,
            json={"message": "Hack", "user_id": "owner"},
        )
        assert forged.status_code == 422

    # App instance 2 (simulating Uvicorn restart on same SQLite DB): history persists!
    app2 = create_app(settings=settings, chat_client=_MemoryAwareFakeChatClient())
    with TestClient(app2) as client2:
        r2 = client2.post(
            "/api/v1/chat",
            headers=owner_headers,
            json={"message": "Tôi tên là gì?", "session_id": "mvp_sess_1"},
        )
        assert r2.status_code == 200
        assert "Thiên" in r2.json()["reply"]

        # Alice cannot hijack, read, or delete owner's session_id
        assert (
            client2.post(
                "/api/v1/chat",
                headers=alice_headers,
                json={"message": "Đọc trộm", "session_id": "mvp_sess_1"},
            ).status_code
            == 403
        )
        assert client2.get("/api/v1/sessions/mvp_sess_1", headers=alice_headers).status_code == 404
        assert (
            client2.delete("/api/v1/sessions/mvp_sess_1", headers=alice_headers).status_code == 404
        )

        # SSE streaming endpoint streams tokens and persists a new session for Alice
        with client2.stream(
            "POST",
            "/api/v1/chat/stream",
            headers=alice_headers,
            json={"message": "Xin chào tôi tên là Lan", "session_id": "alice_sess_1"},
        ) as sse_resp:
            assert sse_resp.status_code == 200
            assert sse_resp.headers["content-type"].startswith("text/event-stream")
            raw_sse = "".join(sse_resp.iter_text())

        assert "event: token" in raw_sse
        assert "event: done" in raw_sse

        # Verify session list & detail endpoints for each user
        owner_sessions = client2.get("/api/v1/sessions", headers=owner_headers).json()
        assert [s["session_id"] for s in owner_sessions] == ["mvp_sess_1"]

        detail = client2.get("/api/v1/sessions/mvp_sess_1", headers=owner_headers)
        assert detail.status_code == 200
        assert detail.json()["turn_count"] == 2
        assert len(detail.json()["messages"]) == 4

        del_resp = client2.delete("/api/v1/sessions/mvp_sess_1", headers=owner_headers)
        assert del_resp.status_code == 200
        assert client2.get("/api/v1/sessions/mvp_sess_1", headers=owner_headers).status_code == 404


def test_health_endpoint_reports_sqlite_ready(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        local_llm_base_url="http://127.0.0.1:9/v1",
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    app = create_app(settings=settings, chat_client=_MemoryAwareFakeChatClient())
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["sqlite_ready"] is True
        assert data["status"] == "degraded"
        assert data["llm"]["reachable"] is False

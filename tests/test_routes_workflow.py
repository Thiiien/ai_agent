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


class _StageAwareFakeClient(BaseChatClient):
    def _inner_get_response(self, *, messages, stream, options, **kwargs):  # type: ignore[no-untyped-def]
        sys_prompt = str(options.get("instructions", "")) + " " + " ".join(
            m.text for m in messages if m.role == "system" and m.text
        )
        if "PlannerAgent" in sys_prompt:
            reply = '{"goal":"Lập kế hoạch","steps":[{"step_id":1,"action":"Kiểm tra ghi chú"}]}'
        elif "ReviewerAgent" in sys_prompt:
            reply = "Báo cáo đã được ReviewerAgent kiểm định."
        else:
            reply = "Phản hồi nhanh từ PersonalAssistant."

        if not stream:
            async def _complete() -> ChatResponse:
                return ChatResponse(messages=[Message(role="assistant", contents=[reply])])

            return _complete()

        async def _stream():  # type: ignore[no-untyped-def]
            yield ChatResponseUpdate(role="assistant", contents=[Content.from_text(reply)])

        return ResponseStream(_stream(), finalizer=ChatResponse.from_updates)


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.1, 0.2, 0.3] for _ in texts]


def test_routes_chat_fast_vs_plan_modes_on_rest_and_sse(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
    )
    app = create_app(
        settings=settings,
        chat_client=_StageAwareFakeClient(),
        embed_fn=_const_embed,
    )

    with TestClient(app) as client:
        # Default auto on simple query -> 'fast'
        r_fast = client.post(
            "/api/v1/chat",
            json={"message": "Chào buổi sáng!", "session_id": "wf_sess", "mode": "auto"},
        )
        assert r_fast.status_code == 200
        assert r_fast.json()["execution_mode"] == "fast"

        # Explicit mode='plan' on REST -> 'workflow_plan' + Reviewer output persisted
        r_plan = client.post(
            "/api/v1/chat",
            json={"message": "Tổng hợp tiến độ", "session_id": "wf_sess", "mode": "plan"},
        )
        assert r_plan.status_code == 200
        assert r_plan.json()["execution_mode"] == "workflow_plan"
        assert "ReviewerAgent kiểm định" in r_plan.json()["reply"]

        # Explicit mode='plan' on SSE -> emits planning -> executing -> reviewing stages
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "Tổng hợp tiến độ SSE", "session_id": "wf_sess", "mode": "plan"},
        ) as sse:
            assert sse.status_code == 200
            raw = "".join(sse.iter_text())

        assert '"stage": "planning"' in raw
        assert '"stage": "executing"' in raw
        assert '"stage": "reviewing"' in raw
        assert '"execution_mode": "workflow_plan"' in raw

        # Session history recorded all 3 turns seamlessly
        detail = client.get("/api/v1/sessions/wf_sess").json()
        assert detail["turn_count"] == 3
        assert len(detail["messages"]) == 6

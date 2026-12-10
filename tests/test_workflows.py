import json

from agent_framework import (
    BaseChatClient,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    Message,
    ResponseStream,
)

from app.agents.workflows import (
    MAX_PLAN_STEPS,
    build_plan_execute_review_workflow,
    parse_and_cap_plan,
    stream_plan_workflow,
)


def test_parse_and_cap_plan_handles_fenced_json_and_truncates_to_4_steps() -> None:
    raw_fenced = """```json
    {
      "goal": "Tổng hợp dự án tuần tới",
      "steps": [
        {"step_id": 1, "action": "Đọc ghi chú"},
        {"step_id": 2, "action": "Xem task"},
        {"step_id": 3, "action": "Tra cứu RAG"},
        {"step_id": 4, "action": "Đối chiếu hạn"},
        {"step_id": 5, "action": "Bước thừa 5"},
        {"step_id": 6, "action": "Bước thừa 6"}
      ]
    }
    ```"""
    plan = parse_and_cap_plan(raw_fenced)
    assert plan.goal == "Tổng hợp dự án tuần tới"
    assert len(plan.steps) == MAX_PLAN_STEPS
    assert [s.step_id for s in plan.steps] == [1, 2, 3, 4]


async def test_workflow_chain_caps_plan_and_emits_three_stages() -> None:
    executor_saw_prompt: list[str] = []

    class _WorkflowFakeClient(BaseChatClient):
        def _inner_get_response(self, *, messages, stream, options, **kwargs):  # type: ignore[no-untyped-def]
            sys_prompt = str(options.get("instructions", "")) + " " + " ".join(
                m.text for m in messages if m.role == "system" and m.text
            )
            if "PlannerAgent" in sys_prompt:
                text = json.dumps(
                    {
                        "goal": "Kiểm tra tiến độ",
                        "steps": [{"step_id": i, "action": f"Bước {i}"} for i in range(1, 7)],
                    },
                    ensure_ascii=False,
                )
            elif "ReviewerAgent" in sys_prompt:
                text = "Bản tổng hợp cuối cùng đã kiểm duyệt."
            else:
                executor_saw_prompt.extend(m.text for m in messages if m.text)
                text = "Kết quả thực thi 4 bước."

            if not stream:
                async def _complete() -> ChatResponse:
                    return ChatResponse(messages=[Message(role="assistant", contents=[text])])

                return _complete()

            async def _stream():  # type: ignore[no-untyped-def]
                yield ChatResponseUpdate(role="assistant", contents=[Content.from_text(text)])

            return ResponseStream(_stream(), finalizer=ChatResponse.from_updates)

    wf, cap_mw = build_plan_execute_review_workflow(_WorkflowFakeClient())
    stages: list[str] = []
    tokens: list[str] = []
    async for ev_type, payload in stream_plan_workflow(wf, "Hãy lập kế hoạch tổng thể"):
        if ev_type == "stage":
            stages.append(payload["stage"])
        elif ev_type == "token":
            tokens.append(payload["text"])

    assert stages == ["planning", "executing", "reviewing"]
    assert "".join(tokens) == "Bản tổng hợp cuối cùng đã kiểm duyệt."
    assert cap_mw.last_plan is not None
    assert len(cap_mw.last_plan.steps) == 4
    assert all("Bước 5" not in p for p in executor_saw_prompt)

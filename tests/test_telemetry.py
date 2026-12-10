from app.core.telemetry import trace_chat_turn


def test_trace_chat_turn_tracks_tools_denials_and_latency() -> None:
    with trace_chat_turn(
        session_id="sess_1",
        user_id="owner",
        execution_mode="fast",
        model="ai-agent-llm",
    ) as metrics:
        metrics.record_tool("executed")
        metrics.record_tool("denied")
        metrics.status = "completed"

    assert metrics.tool_count == 2
    assert metrics.denied_count == 1
    assert metrics.latency_ms >= 0

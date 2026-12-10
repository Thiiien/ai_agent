from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any


def _acquire_tracer() -> Any | None:
    try:
        from agent_framework.observability import get_tracer

        return get_tracer()
    except Exception:  # noqa: BLE001
        return None


@dataclass(slots=True)
class TurnTelemetry:
    started_at: float = field(default_factory=time.perf_counter)
    tool_count: int = 0
    denied_count: int = 0
    status: str = "completed"

    def record_tool(self, outcome: str) -> None:
        self.tool_count += 1
        if outcome == "denied":
            self.denied_count += 1

    @property
    def latency_ms(self) -> int:
        return max(0, int((time.perf_counter() - self.started_at) * 1000))


@contextmanager
def trace_chat_turn(
    *,
    session_id: str,
    user_id: str,
    execution_mode: str,
    model: str,
) -> Iterator[TurnTelemetry]:
    metrics = TurnTelemetry()
    tracer = _acquire_tracer()
    if tracer is None:
        yield metrics
        return

    with tracer.start_as_current_span("ai_agent.chat_turn") as span:
        span.set_attribute("ai_agent.session_id", session_id)
        span.set_attribute("ai_agent.user_id", user_id)
        span.set_attribute("ai_agent.execution_mode", execution_mode)
        span.set_attribute("ai_agent.model", model)
        try:
            yield metrics
        finally:
            span.set_attribute("ai_agent.tool_count", metrics.tool_count)
            span.set_attribute("ai_agent.denied_count", metrics.denied_count)
            span.set_attribute("ai_agent.status", metrics.status)
            span.set_attribute("ai_agent.latency_ms", metrics.latency_ms)

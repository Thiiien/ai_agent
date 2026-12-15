from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from agent_framework import (
    AgentContext,
    AgentExecutor,
    AgentMiddleware,
    Message,
    WorkflowBuilder,
)
from pydantic import BaseModel, Field, field_validator

from app.agents.assistant import create_personal_assistant, load_prompt_file
from app.core.reasoning import (
    ReasoningSanitizerMiddleware,
    ReasoningStreamFilter,
    strip_reasoning_thoughts,
)
from app.rag.retriever import DEFAULT_KNOWLEDGE_CUTOFF, GroundedKnowledgeMiddleware

MAX_PLAN_STEPS = 4
HARD_MAX_PLAN_STEPS = 12


def _extract_plan_json_object(text: str) -> dict[str, Any] | None:
    """Scan '{' positions with JSONDecoder so non-JSON braces in prose never corrupt plan parsing."""
    decoder = json.JSONDecoder()
    fallback_dict: dict[str, Any] | None = None
    pos = 0
    while True:
        idx = text.find("{", pos)
        if idx == -1:
            return fallback_dict
        try:
            parsed, _ = decoder.raw_decode(text, idx)
            if isinstance(parsed, dict):
                if isinstance(parsed.get("steps"), list):
                    return parsed
                if fallback_dict is None:
                    fallback_dict = parsed
        except json.JSONDecodeError:
            pass
        pos = idx + 1

STAGE_BY_EXECUTOR_ID: dict[str, str] = {
    "planner": "planning",
    "executor": "executing",
    "reviewer": "reviewing",
}


class PlanStep(BaseModel):
    step_id: int
    action: str


class AssistantPlan(BaseModel):
    goal: str
    steps: list[PlanStep] = Field(default_factory=list)

    @field_validator("steps")
    @classmethod
    def _cap_max_steps(cls, value: list[PlanStep]) -> list[PlanStep]:
        capped = value[:HARD_MAX_PLAN_STEPS]
        return [
            PlanStep(step_id=idx, action=step.action.strip())
            for idx, step in enumerate(capped, start=1)
            if step.action.strip()
        ]


def parse_and_cap_plan(
    raw_text: str,
    fallback_goal: str = "",
    *,
    max_steps: int = MAX_PLAN_STEPS,
) -> AssistantPlan:
    """Parse structured or fenced JSON plan output and enforce <= max_steps steps."""
    cap = max(1, min(max_steps, HARD_MAX_PLAN_STEPS))
    clean = strip_reasoning_thoughts(raw_text).strip()
    parsed = _extract_plan_json_object(clean)
    if parsed is not None:
        raw_steps = parsed.get("steps") or []
        norm_steps: list[PlanStep] = []
        for idx, item in enumerate(raw_steps[:cap], start=1):
            if isinstance(item, dict):
                act = str(item.get("action") or item.get("instruction") or "").strip()
            else:
                act = str(item).strip()
            if act:
                norm_steps.append(PlanStep(step_id=idx, action=act))
        goal = str(parsed.get("goal") or fallback_goal or clean[:120]).strip()
        if norm_steps:
            return AssistantPlan(goal=goal, steps=norm_steps)

    lines = [
        re.sub(r"^[\d\.\-\*\)\s]+", "", ln).strip()
        for ln in clean.splitlines()
        if ln.strip() and not ln.strip().startswith("```")
    ]
    steps = [PlanStep(step_id=i, action=ln) for i, ln in enumerate(lines[:cap], start=1)]
    if not steps:
        steps = [PlanStep(step_id=1, action=fallback_goal or "Thực hiện yêu cầu của người dùng")]
    return AssistantPlan(goal=fallback_goal or steps[0].action, steps=steps)


def format_plan_for_executor(
    plan: AssistantPlan,
    *,
    max_steps: int = MAX_PLAN_STEPS,
) -> str:
    step_lines = "\n".join(f"{s.step_id}. {s.action}" for s in plan.steps)
    return (
        f"[Kế hoạch thực thi đã duyệt (tối đa {max_steps} bước)]\n"
        f"Mục tiêu: {plan.goal}\n"
        f"Các bước cần lần lượt thực hiện bằng công cụ:\n{step_lines}"
    )


class PlanCapMiddleware(AgentMiddleware):
    """Sanitizes PlannerAgent output to <= max_steps steps before ExecutorAgent runs."""

    def __init__(self, *, max_steps: int = MAX_PLAN_STEPS) -> None:
        self.max_steps = max(1, min(max_steps, HARD_MAX_PLAN_STEPS))
        self.last_plan: AssistantPlan | None = None

    async def process(
        self,
        context: AgentContext,
        call_next: Callable[[], Awaitable[None]],
    ) -> None:
        msgs = list(context.messages)
        user_goal = next((m.text for m in msgs if m.role == "user" and m.text), "")
        for idx in range(len(msgs) - 1, -1, -1):
            if msgs[idx].role == "assistant" and msgs[idx].text:
                plan = parse_and_cap_plan(
                    msgs[idx].text,
                    fallback_goal=user_goal,
                    max_steps=self.max_steps,
                )
                self.last_plan = plan
                msgs[idx] = Message(
                    role="user",
                    contents=[format_plan_for_executor(plan, max_steps=self.max_steps)],
                )
                context.messages = msgs
                break
        await call_next()


def build_plan_execute_review_workflow(
    chat_client: Any,
    *,
    instructions_extra: str = "",
    tools: list[Any] | None = None,
    executor_middleware: list[Any] | None = None,
    grounded_middleware: GroundedKnowledgeMiddleware | None = None,
    max_plan_steps: int = MAX_PLAN_STEPS,
    knowledge_cutoff: str = DEFAULT_KNOWLEDGE_CUTOFF,
) -> tuple[Any, PlanCapMiddleware]:
    safe_steps = max(1, min(max_plan_steps, HARD_MAX_PLAN_STEPS))
    planner_prompt = load_prompt_file(
        "PLANNER.md",
        knowledge_cutoff=knowledge_cutoff,
        max_plan_steps=safe_steps,
    )
    reviewer_prompt = load_prompt_file(
        "REVIEWER.md",
        knowledge_cutoff=knowledge_cutoff,
        max_plan_steps=safe_steps,
    )
    if instructions_extra.strip():
        planner_prompt = f"{planner_prompt}\n\n{instructions_extra.strip()}"
        reviewer_prompt = f"{reviewer_prompt}\n\n{instructions_extra.strip()}"

    plan_cap_mw = PlanCapMiddleware(max_steps=safe_steps)
    resolved_grounded_mw = grounded_middleware or GroundedKnowledgeMiddleware(
        chat_client,
        knowledge_cutoff=knowledge_cutoff,
    )
    combined_exec_mw = [plan_cap_mw, *(executor_middleware or []), resolved_grounded_mw]

    planner = AgentExecutor(
        chat_client.as_agent(
            name="PlannerAgent",
            instructions=planner_prompt,
            middleware=[ReasoningSanitizerMiddleware()],
        ),
        id="planner",
    )
    executor_node = AgentExecutor(
        create_personal_assistant(
            chat_client,
            instructions_extra=(
                f"{instructions_extra}\n\n"
                f"Hãy thực thi đầy đủ từng bước trong kế hoạch được giao (tối đa {safe_steps} bước) "
                "và báo cáo chi tiết dữ kiện cùng nguồn trích dẫn cho bước kiểm định."
            ).strip(),
            tools=tools or [],
            middleware=combined_exec_mw,
            knowledge_cutoff=knowledge_cutoff,
        ),
        id="executor",
    )
    reviewer = AgentExecutor(
        chat_client.as_agent(
            name="ReviewerAgent",
            instructions=reviewer_prompt,
            middleware=[resolved_grounded_mw],
        ),
        id="reviewer",
    )

    workflow = (
        WorkflowBuilder(start_executor=planner, output_from=[reviewer])
        .add_chain([planner, executor_node, reviewer])
        .build()
    )
    return workflow, plan_cap_mw


async def run_plan_workflow_sync(workflow: Any, prompt: str) -> str:
    chunks: list[str] = []
    async for ev_type, payload in stream_plan_workflow(workflow, prompt):
        if ev_type == "token":
            chunks.append(str(payload.get("text", "")))
    return "".join(chunks).strip()


async def stream_plan_workflow(
    workflow: Any,
    prompt: str,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    emitted_stages: set[str] = set()
    thought_filter = ReasoningStreamFilter()
    async for event in workflow.run(prompt, stream=True):
        if event.type == "executor_invoked":
            stage = STAGE_BY_EXECUTOR_ID.get(str(getattr(event, "executor_id", "")))
            if stage and stage not in emitted_stages:
                emitted_stages.add(stage)
                yield ("stage", {"stage": stage})
        elif event.type == "output" and getattr(event, "executor_id", "") == "reviewer":
            data = getattr(event, "data", None)
            text = getattr(data, "text", None)
            if text is None and isinstance(data, str):
                text = data
            if text:
                cleaned = thought_filter.feed(str(text))
                if cleaned:
                    yield ("token", {"text": cleaned})
    flushed = thought_filter.flush()
    if flushed:
        yield ("token", {"text": flushed})

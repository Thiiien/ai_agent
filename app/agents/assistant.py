from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from agent_framework import FunctionInvocationContext, FunctionMiddleware
from pydantic import ValidationError

from app.api.schemas import CitationDTO, ToolCallDTO
from app.core.config import Settings
from app.memory.memory_store import MemoryStore, build_memory_tools
from app.rag.retriever import (
    KnowledgeRetriever,
    build_knowledge_tools,
    make_sandbox_sync_hook,
)
from app.security.access_policy import Principal
from app.tools.mcp_bridge import owner_mcp_tools_context
from app.tools.notes_files import NoteChangedHook, build_notes_tools
from app.tools.tasks_time import build_tasks_time_tools

_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

RiskTier = Literal["low", "medium", "high"]

TOOL_RISK_TIERS: dict[str, RiskTier] = {
    "get_current_datetime": "low",
    "list_sandbox_files": "low",
    "read_sandbox_file": "low",
    "search_personal_knowledge": "low",
    "recall_user_facts": "low",
    "write_personal_note": "medium",
    "manage_todo_task": "medium",
    "remember_user_fact": "medium",
    "forget_user_fact": "medium",
    "delete_sandbox_file": "high",
}


def get_tool_risk_tier(tool_name: str, tool_obj: Any = None) -> RiskTier:
    extra = getattr(tool_obj, "additional_properties", None)
    if isinstance(extra, dict) and extra.get("risk_tier") in ("low", "medium", "high"):
        return extra["risk_tier"]
    return TOOL_RISK_TIERS.get(tool_name, "high")


class TurnToolTracker(FunctionMiddleware):
    """Per-turn MAF function middleware recording tool calls and bounding tool self-healing to 1 retry."""

    def __init__(self) -> None:
        self.calls: list[ToolCallDTO] = []
        self.sse_events: list[tuple[str, dict[str, Any]]] = []
        self._failure_counts: dict[str, int] = {}

    async def process(
        self,
        context: FunctionInvocationContext,
        call_next: Callable[[], Awaitable[None]],
    ) -> None:
        fn_name = context.function.name
        tier = get_tool_risk_tier(fn_name, context.function)
        record = ToolCallDTO(tool_name=fn_name, risk_tier=tier)
        self.calls.append(record)
        self.sse_events.append(
            ("tool_call", {"tool_name": fn_name, "risk_tier": tier, "phase": "start"})
        )
        status_label = "ok"
        try:
            if self._failure_counts.get(fn_name, 0) >= 2:
                status_label = "error_final"
                context.result = (
                    f"ToolError (Final): Công cụ '{fn_name}' đã vượt quá giới hạn 1 lần thử lại. "
                    "Dừng gọi lại công cụ này và thông báo rõ giới hạn cho người dùng."
                )
            else:
                await call_next()
        except PermissionError as exc:
            status_label = "denied"
            context.result = f"AccessDenied: {exc}"
        except (FileNotFoundError, ValueError, ValidationError, RuntimeError) as exc:
            count = self._failure_counts.get(fn_name, 0) + 1
            self._failure_counts[fn_name] = count
            if count == 1:
                status_label = "error"
                context.result = (
                    f"ToolError: {exc} Hãy kiểm tra lại tham số và thử lại đúng 1 lần."
                )
            else:
                status_label = "error_final"
                context.result = (
                    f"ToolError (Final): Công cụ '{fn_name}' vẫn lỗi ({exc}). "
                    "Dừng thử lại và thông báo rõ cho người dùng."
                )
        finally:
            self.sse_events.append(
                (
                    "tool_call",
                    {
                        "tool_name": fn_name,
                        "risk_tier": tier,
                        "phase": "end",
                        "outcome": status_label,
                    },
                )
            )


@lru_cache(maxsize=8)
def load_prompt_file(filename: str) -> str:
    return (_PROMPTS_DIR / filename).read_text(encoding="utf-8").strip()


@asynccontextmanager
async def assistant_session_tools(
    user: Principal,
    settings: Settings,
    *,
    memory_store: MemoryStore | None = None,
    knowledge_retriever: KnowledgeRetriever | None = None,
    citations_sink: list[CitationDTO] | None = None,
    on_note_changed: NoteChangedHook | None = None,
) -> AsyncIterator[list[Any]]:
    db_path = settings.data_dir / "ai_agent.db"
    resolved_mem = memory_store or MemoryStore(db_path)
    resolved_hook = on_note_changed
    if resolved_hook is None and knowledge_retriever is not None:
        resolved_hook = make_sandbox_sync_hook(knowledge_retriever.ingestor)

    core_tools = [
        *build_notes_tools(user, settings, on_note_changed=resolved_hook),
        *build_tasks_time_tools(user, db_path),
        *build_memory_tools(user, resolved_mem),
    ]
    if knowledge_retriever is not None:
        core_tools.extend(
            build_knowledge_tools(user, knowledge_retriever, citations_sink=citations_sink)
        )
    async with owner_mcp_tools_context(user, settings) as mcp_tools:
        yield [*core_tools, *mcp_tools]


def format_profile_context(profile_text: str) -> str:
    clean = profile_text.strip()
    if not clean:
        return ""
    return f"## Hồ sơ cốt lõi của User hiện tại\n{clean}"


def create_personal_assistant(
    chat_client: Any,
    *,
    instructions_extra: str = "",
    tools: list[Any] | None = None,
    middleware: list[Any] | None = None,
) -> Any:
    soul = load_prompt_file("SOUL.md")
    instructions = f"{soul}\n\n{instructions_extra.strip()}" if instructions_extra.strip() else soul
    return chat_client.as_agent(
        name="PersonalAssistant",
        instructions=instructions,
        tools=tools or [],
        middleware=middleware or [],
    )

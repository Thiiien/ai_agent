from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.api.schemas import CitationDTO
from app.core.config import Settings
from app.memory.memory_store import MemoryStore, build_memory_tools
from app.rag.retriever import (
    GroundedKnowledgeMiddleware,
    KnowledgeRetriever,
    build_knowledge_tools,
    make_sandbox_sync_hook,
)
from app.security.access_policy import Principal
from app.security.risk_gate import (
    TOOL_RISK_TIERS,
    RiskGateMiddleware,
    RiskTier,
    get_tool_risk_tier,
)
from app.tools.mcp_bridge import owner_mcp_tools_context
from app.tools.notes_files import NoteChangedHook, build_notes_tools
from app.tools.tasks_time import build_tasks_time_tools
from app.tools.web_learning import build_web_and_learning_tools, get_runtime_web_policy

_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

# Preserve backward-compatible alias used by callers/tests
TurnToolTracker = RiskGateMiddleware

__all__ = [
    "TOOL_RISK_TIERS",
    "RiskGateMiddleware",
    "RiskTier",
    "TurnToolTracker",
    "assistant_session_tools",
    "create_personal_assistant",
    "format_profile_context",
    "get_tool_risk_tier",
    "load_prompt_file",
]


@lru_cache(maxsize=16)
def _read_prompt_cached(path_str: str, mtime_ns: int) -> str:
    _ = mtime_ns
    return Path(path_str).read_text(encoding="utf-8").strip()


def load_prompt_file(filename: str) -> str:
    target = _PROMPTS_DIR / filename
    return _read_prompt_cached(str(target), target.stat().st_mtime_ns)


@asynccontextmanager
async def assistant_session_tools(
    user: Principal,
    settings: Settings,
    *,
    memory_store: MemoryStore | None = None,
    knowledge_retriever: KnowledgeRetriever | None = None,
    citations_sink: list[CitationDTO] | None = None,
    on_note_changed: NoteChangedHook | None = None,
    include_disabled_web_tools: bool = False,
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
    web_policy = await get_runtime_web_policy(db_path, settings)
    web_and_learn = build_web_and_learning_tools(
        user,
        settings,
        ingestor=(knowledge_retriever.ingestor if knowledge_retriever is not None else None),
        on_note_changed=resolved_hook,
        web_transport=settings._web_transport,
        dns_resolver=settings._dns_resolver,
    )
    if web_policy.enable_web_search or include_disabled_web_tools:
        core_tools.extend(web_and_learn)
    else:
        core_tools.extend(t for t in web_and_learn if t.name == "learn_knowledge_note")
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
    mw_list = list(middleware or [])
    if not any(isinstance(m, GroundedKnowledgeMiddleware) for m in mw_list):
        mw_list.append(GroundedKnowledgeMiddleware(chat_client))
    return chat_client.as_agent(
        name="PersonalAssistant",
        instructions=instructions,
        tools=tools or [],
        middleware=mw_list,
    )

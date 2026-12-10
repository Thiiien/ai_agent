from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse

from app.agents.assistant import (
    TurnToolTracker,
    assistant_session_tools,
    create_personal_assistant,
    format_profile_context,
)
from app.agents.router import select_execution_mode
from app.agents.workflows import (
    build_plan_execute_review_workflow,
    run_plan_workflow_sync,
    stream_plan_workflow,
)
from app.api.deps import (
    get_chat_client,
    get_current_user,
    get_knowledge_retriever,
    get_memory_store,
    get_session_store,
    get_settings,
)
from app.api.schemas import ChatMetricsDTO, ChatRequest, ChatResponse, CitationDTO
from app.core.config import Settings
from app.memory.memory_store import MemoryStore
from app.memory.session_store import (
    LoadedSession,
    RollingContextMiddleware,
    SessionStore,
    append_turn_to_session,
    compact_agent_session_history,
    extract_readable_messages,
)
from app.rag.retriever import KnowledgeRetriever
from app.security.access_policy import Principal

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


def _derive_title(existing_title: str, message: str) -> str:
    if existing_title.strip():
        return existing_title
    compact = " ".join(message.split())
    return compact[:60]


def _format_sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _build_workflow_context(loaded: LoadedSession, profile_ctx: str) -> str:
    blocks: list[str] = []
    if profile_ctx.strip():
        blocks.append(profile_ctx.strip())
    if loaded.summary.strip():
        blocks.append(f"## Tóm tắt hội thoại trước đó\n{loaded.summary.strip()}")
    prior = extract_readable_messages(loaded.session.to_dict())[-4:]
    if prior:
        recent_lines = "\n".join(f"- {m['role']}: {m['text'][:300]}" for m in prior)
        blocks.append(f"## Ngữ cảnh gần nhất trong phiên\n{recent_lines}")
    return "\n\n".join(blocks)


async def _prepare_session(
    req: ChatRequest,
    user: Principal,
    store: SessionStore,
    agent: Any,
) -> LoadedSession:
    try:
        return await store.load_or_create(req.session_id, user.user_id, agent)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("", response_model=ChatResponse)
async def chat_sync(
    req: ChatRequest,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    store: SessionStore = Depends(get_session_store),
    memory_store: MemoryStore = Depends(get_memory_store),
    retriever: KnowledgeRetriever = Depends(get_knowledge_retriever),
    chat_client: Any = Depends(get_chat_client),
) -> ChatResponse:
    started = time.perf_counter()
    probe_agent = create_personal_assistant(chat_client)
    loaded = await _prepare_session(req, user, store, probe_agent)
    profile_ctx = format_profile_context(await memory_store.get_profile(user.user_id))
    exec_mode = select_execution_mode(req.message, req.mode)

    tracker = TurnToolTracker()
    citations: list[CitationDTO] = []
    rolling_mw = RollingContextMiddleware(chat_client, initial_summary=loaded.summary)

    async with assistant_session_tools(
        user,
        settings,
        memory_store=memory_store,
        knowledge_retriever=retriever,
        citations_sink=citations,
    ) as tools:
        if exec_mode == "workflow_plan":
            wf_ctx = _build_workflow_context(loaded, profile_ctx)
            workflow, _ = build_plan_execute_review_workflow(
                chat_client,
                instructions_extra=wf_ctx,
                tools=tools,
                executor_middleware=[tracker],
            )
            reply_text = await run_plan_workflow_sync(workflow, req.message)
            append_turn_to_session(loaded.session, req.message, reply_text)
        else:
            agent = create_personal_assistant(
                chat_client,
                instructions_extra=profile_ctx,
                tools=tools,
                middleware=[rolling_mw, tracker],
            )
            resp = await agent.run(req.message, session=loaded.session)
            reply_text = resp.text

    if rolling_mw.compacted:
        compact_agent_session_history(loaded.session)

    await store.save(
        session_id=loaded.session_id,
        user_id=user.user_id,
        session=loaded.session,
        title=_derive_title(loaded.title, req.message),
        summary=rolling_mw.summary,
        turn_count=loaded.turn_count + 1,
    )
    latency_ms = int((time.perf_counter() - started) * 1000)
    return ChatResponse(
        session_id=loaded.session_id,
        status="completed",
        reply=reply_text,
        execution_mode=exec_mode,
        tool_calls=tracker.calls,
        citations=citations,
        metrics=ChatMetricsDTO(latency_ms=latency_ms, model=settings.local_llm_model_id),
    )


@router.post("/stream")
async def chat_stream(
    req: ChatRequest,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    store: SessionStore = Depends(get_session_store),
    memory_store: MemoryStore = Depends(get_memory_store),
    retriever: KnowledgeRetriever = Depends(get_knowledge_retriever),
    chat_client: Any = Depends(get_chat_client),
) -> StreamingResponse:
    started = time.perf_counter()
    probe_agent = create_personal_assistant(chat_client)
    loaded = await _prepare_session(req, user, store, probe_agent)
    profile_ctx = format_profile_context(await memory_store.get_profile(user.user_id))
    exec_mode = select_execution_mode(req.message, req.mode)

    async def _event_stream() -> AsyncIterator[str]:
        tracker = TurnToolTracker()
        citations: list[CitationDTO] = []
        rolling_mw = RollingContextMiddleware(chat_client, initial_summary=loaded.summary)
        collected_reply: list[str] = []

        async with assistant_session_tools(
            user,
            settings,
            memory_store=memory_store,
            knowledge_retriever=retriever,
            citations_sink=citations,
        ) as tools:
            if exec_mode == "workflow_plan":
                wf_ctx = _build_workflow_context(loaded, profile_ctx)
                workflow, _ = build_plan_execute_review_workflow(
                    chat_client,
                    instructions_extra=wf_ctx,
                    tools=tools,
                    executor_middleware=[tracker],
                )
                async for ev_type, payload in stream_plan_workflow(workflow, req.message):
                    while tracker.sse_events:
                        ev_name, ev_data = tracker.sse_events.pop(0)
                        yield _format_sse(ev_name, ev_data)
                    if ev_type == "token":
                        collected_reply.append(str(payload.get("text", "")))
                    yield _format_sse(ev_type, payload)
                append_turn_to_session(loaded.session, req.message, "".join(collected_reply))
            else:
                agent = create_personal_assistant(
                    chat_client,
                    instructions_extra=profile_ctx,
                    tools=tools,
                    middleware=[rolling_mw, tracker],
                )
                async for update in agent.run(req.message, session=loaded.session, stream=True):
                    while tracker.sse_events:
                        ev_name, ev_data = tracker.sse_events.pop(0)
                        yield _format_sse(ev_name, ev_data)
                    chunk = update.text
                    if chunk:
                        yield _format_sse("token", {"text": chunk})

            while tracker.sse_events:
                ev_name, ev_data = tracker.sse_events.pop(0)
                yield _format_sse(ev_name, ev_data)

        if rolling_mw.compacted:
            compact_agent_session_history(loaded.session)

        await store.save(
            session_id=loaded.session_id,
            user_id=user.user_id,
            session=loaded.session,
            title=_derive_title(loaded.title, req.message),
            summary=rolling_mw.summary,
            turn_count=loaded.turn_count + 1,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        yield _format_sse(
            "done",
            {
                "session_id": loaded.session_id,
                "status": "completed",
                "execution_mode": exec_mode,
                "tool_calls": [c.model_dump() for c in tracker.calls],
                "citations": [c.model_dump() for c in citations],
                "metrics": {
                    "latency_ms": latency_ms,
                    "model": settings.local_llm_model_id,
                },
            },
        )

    return StreamingResponse(_event_stream(), media_type="text/event-stream")

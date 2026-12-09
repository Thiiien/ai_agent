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
)
from app.api.deps import get_chat_client, get_current_user, get_session_store, get_settings
from app.api.schemas import ChatMetricsDTO, ChatRequest, ChatResponse
from app.core.config import Settings
from app.memory.session_store import LoadedSession, SessionStore
from app.security.access_policy import Principal

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


def _derive_title(existing_title: str, message: str) -> str:
    if existing_title.strip():
        return existing_title
    compact = " ".join(message.split())
    return compact[:60]


def _format_sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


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
    chat_client: Any = Depends(get_chat_client),
) -> ChatResponse:
    started = time.perf_counter()
    tracker = TurnToolTracker()
    async with assistant_session_tools(user, settings) as tools:
        agent = create_personal_assistant(
            chat_client,
            tools=tools,
            middleware=[tracker],
        )
        loaded = await _prepare_session(req, user, store, agent)
        resp = await agent.run(req.message, session=loaded.session)

    await store.save(
        session_id=loaded.session_id,
        user_id=user.user_id,
        session=loaded.session,
        title=_derive_title(loaded.title, req.message),
        summary=loaded.summary,
        turn_count=loaded.turn_count + 1,
    )
    latency_ms = int((time.perf_counter() - started) * 1000)
    return ChatResponse(
        session_id=loaded.session_id,
        status="completed",
        reply=resp.text,
        execution_mode="fast",
        tool_calls=tracker.calls,
        metrics=ChatMetricsDTO(latency_ms=latency_ms, model=settings.local_llm_model_id),
    )


@router.post("/stream")
async def chat_stream(
    req: ChatRequest,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    store: SessionStore = Depends(get_session_store),
    chat_client: Any = Depends(get_chat_client),
) -> StreamingResponse:
    started = time.perf_counter()
    probe_agent = create_personal_assistant(chat_client)
    loaded = await _prepare_session(req, user, store, probe_agent)

    async def _event_stream() -> AsyncIterator[str]:
        tracker = TurnToolTracker()
        async with assistant_session_tools(user, settings) as tools:
            agent = create_personal_assistant(
                chat_client,
                tools=tools,
                middleware=[tracker],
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

        await store.save(
            session_id=loaded.session_id,
            user_id=user.user_id,
            session=loaded.session,
            title=_derive_title(loaded.title, req.message),
            summary=loaded.summary,
            turn_count=loaded.turn_count + 1,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        yield _format_sse(
            "done",
            {
                "session_id": loaded.session_id,
                "status": "completed",
                "execution_mode": "fast",
                "tool_calls": [c.model_dump() for c in tracker.calls],
                "metrics": {
                    "latency_ms": latency_ms,
                    "model": settings.local_llm_model_id,
                },
            },
        )

    return StreamingResponse(_event_stream(), media_type="text/event-stream")

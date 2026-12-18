from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from app.api.schemas import ApprovalRequestDTO, CitationDTO, ToolCallDTO
from app.bridges.store import BridgeStore
from app.bridges.tools import build_connected_device_tools
from app.core.config import Settings
from app.core.llm_client import is_tool_calling_unsupported_error
from app.core.reasoning import sanitize_reply_text
from app.memory.db import init_db, run_db
from app.memory.session_store import (
    RollingContextMiddleware,
    SessionStore,
    validate_session_id,
)
from app.rag.retriever import (
    DEFAULT_KNOWLEDGE_CUTOFF,
    GroundedKnowledgeMiddleware,
    KnowledgeRetriever,
    build_knowledge_tools,
)
from app.security.access_policy import OWNER_USER_ID, Principal
from app.security.receipts import ReceiptLedger
from app.security.risk_gate import ApprovalStore, RiskGateMiddleware
from app.security.secret_guard import contains_secret_or_connection_string, redact_inline_secrets
from app.tools.tasks_time import build_tasks_time_tools
from app.voice_station.store import (
    get_voice_station_settings,
    validate_station_id,
)

SHARED_ROOM_USER_ID = "shared_room"
SHARED_ROOM_PRINCIPAL = Principal(
    user_id=SHARED_ROOM_USER_ID,
    is_owner=False,
    impersonated_by=None,
)

HIGH_RISK_SPOKEN_APPROVAL_REPLY = (
    "Hành động này cần xác nhận an toàn. "
    "Vui lòng mở điện thoại để phê duyệt trước khi thực hiện."
)

_RISK_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2}


@dataclass(slots=True)
class VoiceStationTurnResult:
    station_id: str
    room_area: str
    session_id: str
    scope: Literal["shared_room"] = "shared_room"
    status: Literal["completed", "pending_approval"] = "completed"
    reply: str = ""
    tool_calls: list[ToolCallDTO] = field(default_factory=list)
    citations: list[CitationDTO] = field(default_factory=list)
    approval_request: ApprovalRequestDTO | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "station_id": self.station_id,
            "room_area": self.room_area,
            "session_id": self.session_id,
            "scope": self.scope,
            "status": self.status,
            "reply": self.reply,
            "tool_calls": [tc.model_dump() for tc in self.tool_calls],
            "citations": [c.model_dump() for c in self.citations],
            "approval_request": (
                self.approval_request.model_dump()
                if self.approval_request is not None
                else None
            ),
        }


async def build_shared_room_tools(
    settings: Settings,
    *,
    retriever: KnowledgeRetriever | None,
    bridge_store: BridgeStore,
    citations_sink: list[CitationDTO] | None = None,
    risk_gate: RiskGateMiddleware | None = None,
    user_question_hint: str = "",
) -> list[Any]:
    """Assemble strictly Shared Room tools: clock, public KB, and authorized room devices only."""
    db_path = settings.data_dir / "ai_agent.db"
    clock_tools = [
        t
        for t in build_tasks_time_tools(
            SHARED_ROOM_PRINCIPAL,
            db_path,
            max_output_chars=settings.max_tool_output_chars,
        )
        if getattr(t, "name", "") == "get_current_datetime"
    ]
    tools: list[Any] = [*clock_tools]
    if retriever is not None:
        tools.extend(
            build_knowledge_tools(
                SHARED_ROOM_PRINCIPAL,
                retriever,
                citations_sink=citations_sink,
                settings=settings,
                risk_gate=risk_gate,
                user_question_hint=user_question_hint,
            )
        )
    if await bridge_store.has_authorized_devices(SHARED_ROOM_PRINCIPAL):
        tools.extend(build_connected_device_tools(SHARED_ROOM_PRINCIPAL, settings, bridge_store))
    return tools


def create_shared_room_assistant(
    chat_client: Any,
    *,
    room_area: str = "",
    weather_summary: str = "",
    tools: list[Any] | None = None,
    middleware: list[Any] | None = None,
    knowledge_cutoff: str = DEFAULT_KNOWLEDGE_CUTOFF,
) -> Any:
    context_lines = [
        "You are Aegis Voice Station operating strictly in Shared Room mode.",
        "- Reply concisely in 1-3 natural spoken sentences matching the speaker's language (Vietnamese by default), suitable for text-to-speech playback.",
        "- Avoid markdown tables, bullet walls, XML tags, or code blocks.",
        "- You only have access to shared/public household info, public Knowledge Base documents, time, outdoor weather, and public Connected Devices authorized for this room.",
        "- NEVER claim access to private user notes, personal memory, private tasks, or mobile device notifications.",
        f"- Current local date and time: {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')}.",
        f"- General reference knowledge is current up to {knowledge_cutoff}.",
    ]
    if room_area.strip():
        context_lines.append(f"- Current room area: {room_area.strip()}.")
    if weather_summary.strip():
        context_lines.append(f"- Latest shared outdoor weather: {weather_summary.strip()}.")
    instructions = "\n".join(context_lines)
    mw_list = list(middleware or [])
    if not any(isinstance(m, GroundedKnowledgeMiddleware) for m in mw_list):
        mw_list.append(GroundedKnowledgeMiddleware(chat_client, knowledge_cutoff=knowledge_cutoff))
    return chat_client.as_agent(
        name="SharedRoomVoiceAssistant",
        instructions=instructions,
        tools=tools or [],
        middleware=mw_list,
    )


def _highest_risk_tier(calls: list[ToolCallDTO]) -> str:
    best = "low"
    for tc in calls:
        if _RISK_RANK.get(tc.risk_tier, 0) > _RISK_RANK.get(best, 0):
            best = tc.risk_tier
    return best


async def run_shared_room_turn(
    *,
    station_id: str,
    transcript: str,
    room_area: str = "",
    session_id: str | None = None,
    weather_summary: str = "",
    settings: Settings,
    chat_client: Any,
    retriever: KnowledgeRetriever | None,
    bridge_store: BridgeStore,
    approval_store: ApprovalStore,
    ledger: ReceiptLedger,
    session_store: SessionStore | None = None,
) -> VoiceStationTurnResult:
    clean_station_id = validate_station_id(station_id)
    clean_area = str(room_area or "").strip()[:120]
    resolved_session_id = (
        validate_session_id(str(session_id))
        if session_id and str(session_id).strip()
        else f"voice:{clean_station_id}:{uuid4().hex[:12]}"
    )
    station_meta = {
        "station_id": clean_station_id,
        "room_area": clean_area,
        "scope": "shared_room",
    }

    vs_settings = await get_voice_station_settings(settings.data_dir / "ai_agent.db")
    if not vs_settings.enabled:
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=SHARED_ROOM_USER_ID,
            session_id=resolved_session_id,
            tool_name="voice_station_turn",
            risk_tier="low",
            outcome="denied",
            args_obj={"station_id": clean_station_id, "transcript_len": len(transcript)},
            result_obj="Voice Station microphone listening is disabled by Owner",
            metadata={**station_meta, "reason": "voice_station_disabled"},
        )
        raise PermissionError("Voice Station is currently disabled (privacy mute enabled).")

    clean_transcript = " ".join(str(transcript or "").split()).strip()
    if not clean_transcript:
        raise ValueError("transcript must not be empty")
    secret_in_msg = contains_secret_or_connection_string(clean_transcript)
    safe_transcript = redact_inline_secrets(clean_transcript)

    citations: list[CitationDTO] = []
    gate = RiskGateMiddleware(
        user=SHARED_ROOM_PRINCIPAL,
        session_id=resolved_session_id,
        sandbox_dir=None,
        settings=settings,
        secret_input_detected=secret_in_msg,
        ledger=ledger,
        approval_store=approval_store,
        approval_target_user_id=OWNER_USER_ID,
        approval_requires_owner=True,
        receipt_metadata=station_meta,
    )
    grounded_mw = GroundedKnowledgeMiddleware(
        chat_client,
        retriever=retriever,
        user=SHARED_ROOM_PRINCIPAL,
        citations_sink=citations,
        settings=settings,
        risk_gate=gate,
    )
    tools = await build_shared_room_tools(
        settings,
        retriever=retriever,
        bridge_store=bridge_store,
        citations_sink=citations,
        risk_gate=gate,
        user_question_hint=safe_transcript,
    )

    reply_text = ""
    compaction_mw = (
        RollingContextMiddleware(chat_client, allow_llm_summary=False)
        if session_store is not None
        else None
    )
    agent_middleware: list[Any] = [gate, grounded_mw]
    fallback_middleware: list[Any] = [grounded_mw]
    if compaction_mw is not None:
        agent_middleware.insert(0, compaction_mw)
        fallback_middleware.insert(0, compaction_mw)

    agent = create_shared_room_assistant(
        chat_client,
        room_area=clean_area,
        weather_summary=weather_summary,
        tools=tools,
        middleware=agent_middleware,
        knowledge_cutoff=settings.model_knowledge_cutoff,
    )
    loaded = None
    if session_store is not None:
        await run_db(init_db, session_store.db_path)
        loaded = await session_store.load_or_create(
            resolved_session_id,
            SHARED_ROOM_USER_ID,
            agent,
        )
        if compaction_mw is not None:
            compaction_mw.summary = loaded.summary

    run_kwargs: dict[str, Any] = {"session": loaded.session} if loaded is not None else {}
    try:
        resp = await agent.run(safe_transcript, **run_kwargs)
        reply_text = sanitize_reply_text(resp.text or "", user_message=safe_transcript)
    except Exception as exc:
        if not is_tool_calling_unsupported_error(exc):
            raise
        fallback_agent = create_shared_room_assistant(
            chat_client,
            room_area=clean_area,
            weather_summary=weather_summary,
            tools=[],
            middleware=fallback_middleware,
            knowledge_cutoff=settings.model_knowledge_cutoff,
        )
        if session_store is not None:
            loaded = await session_store.load_or_create(
                resolved_session_id,
                SHARED_ROOM_USER_ID,
                fallback_agent,
            )
            run_kwargs = {"session": loaded.session}
        resp = await fallback_agent.run(safe_transcript, **run_kwargs)
        reply_text = sanitize_reply_text(resp.text or "", user_message=safe_transcript)

    if gate.pending_approval is not None:
        appr = gate.pending_approval
        await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=SHARED_ROOM_USER_ID,
            session_id=resolved_session_id,
            tool_name="voice_station_turn",
            risk_tier="high",
            outcome="pending_approval",
            args_obj={"station_id": clean_station_id, "transcript": safe_transcript},
            result_obj={"approval_id": appr.approval_id, "tool_name": appr.tool_name},
            metadata={**station_meta, "approval_id": appr.approval_id},
        )
        return VoiceStationTurnResult(
            station_id=clean_station_id,
            room_area=clean_area,
            session_id=resolved_session_id,
            status="pending_approval",
            reply=HIGH_RISK_SPOKEN_APPROVAL_REPLY,
            tool_calls=gate.calls,
            citations=citations,
            approval_request=appr,
        )

    if session_store is not None and loaded is not None:
        await session_store.save(
            session_id=loaded.session_id,
            user_id=SHARED_ROOM_USER_ID,
            session=loaded.session,
            title=loaded.title or safe_transcript[:80],
            summary=compaction_mw.summary if compaction_mw is not None else loaded.summary,
            turn_count=loaded.turn_count + 1,
        )

    await ledger.append_receipt(
        receipt_type="agent.tool_call.v1",
        user_id=SHARED_ROOM_USER_ID,
        session_id=resolved_session_id,
        tool_name="voice_station_turn",
        risk_tier=_highest_risk_tier(gate.calls),
        outcome="executed",
        args_obj={"station_id": clean_station_id, "transcript": safe_transcript},
        result_obj={"reply": reply_text, "tool_count": len(gate.calls)},
        metadata=station_meta,
    )
    return VoiceStationTurnResult(
        station_id=clean_station_id,
        room_area=clean_area,
        session_id=resolved_session_id,
        status="completed",
        reply=reply_text,
        tool_calls=gate.calls,
        citations=citations,
    )

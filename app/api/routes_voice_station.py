from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.deps import (
    get_approval_store,
    get_bridge_store,
    get_chat_client,
    get_knowledge_retriever,
    get_proactive_engine,
    get_receipt_ledger,
    get_session_store,
    get_settings,
    get_voice_station_hub,
    require_owner,
    require_voice_station_or_owner,
)
from app.bridges.store import BridgeStore
from app.core.config import Settings
from app.memory.session_store import SessionStore
from app.rag.retriever import KnowledgeRetriever
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger
from app.security.risk_gate import ApprovalStore
from app.voice_station.proactive import (
    ProactiveAnnouncementEngine,
    _clean_person_user_mappings,
    get_proactive_announcement_settings,
    latest_weather_summary_from_state,
    save_proactive_announcement_settings,
)
from app.voice_station.shared_room import run_shared_room_turn
from app.voice_station.store import (
    DEFAULT_PLAYBACK_TTL_SECONDS,
    VoiceStationHub,
    get_voice_station_settings,
    save_voice_station_settings,
)

router = APIRouter(prefix="/api/v1/voice-station", tags=["voice-station"])


class VoiceStationSettingsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    wake_name: str | None = None
    wake_aliases: list[str] | None = None
    language: str | None = None
    stt_model: str | None = None
    tts_engine: str | None = None
    tts_voice: str | None = None
    input_device: str | None = None
    output_device: str | None = None
    vad_threshold: float | None = None
    barge_in_enabled: bool | None = None


class ProactiveSettingsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proactive_enabled: bool | None = None
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None
    announcement_cooldown_seconds: int | None = None
    arrival_trigger_device_ids: list[str] | None = None
    person_user_mappings: dict[str, str] | None = None
    allow_spoken_briefing_on_arrival: dict[str, bool] | None = None

    @field_validator("person_user_mappings")
    @classmethod
    def _validate_person_user_mappings(
        cls, value: dict[str, str] | None
    ) -> dict[str, str] | None:
        if value is None:
            return None
        return _clean_person_user_mappings(value)


class StationHeartbeatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    station_id: str = Field(min_length=1, max_length=64)
    room_area: str = Field(default="", max_length=120)
    listening_state: str = Field(default="idle", max_length=32)
    mic_available: bool = True
    speaker_available: bool = True
    active_wake_name: str = Field(default="Aegis", max_length=64)
    active_stt_engine: str = Field(default="", max_length=80)
    active_tts_engine: str = Field(default="", max_length=80)
    input_devices: list[dict[str, Any]] = Field(default_factory=list)
    output_devices: list[dict[str, Any]] = Field(default_factory=list)
    active_conversation: bool = False
    last_error: str = Field(default="", max_length=300)
    last_heard_text: str = Field(default="", max_length=240)
    last_wake_matched: bool | None = None
    last_reply_preview: str = Field(default="", max_length=240)
    last_heard_at: str = Field(default="", max_length=64)


class TestSpeakRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    station_id: str | None = Field(default=None, max_length=64)
    text: str = Field(
        default="Xin chào, đây là kiểm tra âm thanh từ trạm giọng nói Aegis.",
        min_length=1,
        max_length=2000,
    )
    ttl_seconds: float = Field(default=DEFAULT_PLAYBACK_TTL_SECONDS, ge=5.0, le=600.0)


class MicTestStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    station_id: str | None = Field(default=None, max_length=64)
    duration_seconds: float = Field(default=4.0, ge=1.5, le=8.0)


class MicTestReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["recording", "completed", "failed"]
    peak_level: float = Field(default=0.0, ge=0.0, le=1.0)
    rms_level: float = Field(default=0.0, ge=0.0, le=1.0)
    max_vad_prob: float = Field(default=0.0, ge=0.0, le=1.0)
    transcript: str = Field(default="", max_length=240)
    stt_latency_ms: int = Field(default=0, ge=0, le=120000)
    stt_engine: str = Field(default="", max_length=80)
    wake_name: str = Field(default="", max_length=64)
    wake_matched: bool | None = None
    matched_phrase: str = Field(default="", max_length=64)
    error: str = Field(default="", max_length=300)


class TestAnnouncementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str | None = Field(default=None, max_length=160)
    station_id: str | None = Field(default=None, max_length=64)
    room_area: str = Field(default="", max_length=120)
    person_user_id: str | None = Field(default=None, max_length=64)
    ttl_seconds: float = Field(default=DEFAULT_PLAYBACK_TTL_SECONDS, ge=5.0, le=600.0)
    respect_rules: bool = False


class PlaybackAckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(default="played", max_length=32)


class VoiceStationTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    station_id: str = Field(default="living_room", min_length=1, max_length=64)
    room_area: str = Field(default="", max_length=120)
    transcript: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=128)


@router.get("/settings")
async def get_settings_endpoint(
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    vs = await get_voice_station_settings(settings.data_dir / "ai_agent.db")
    return vs.to_dict()


@router.put("/settings")
async def update_settings_endpoint(
    req: VoiceStationSettingsUpdateRequest,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    updates = req.model_dump(exclude_none=True)
    try:
        saved = await save_voice_station_settings(
            settings.data_dir / "ai_agent.db",
            updates,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="update_voice_station_settings",
        risk_tier="high",
        outcome="executed",
        args_obj=updates,
        result_obj=saved.to_dict(),
    )
    return saved.to_dict()


@router.get("/proactive-settings")
async def get_proactive_settings_endpoint(
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    ps = await get_proactive_announcement_settings(settings.data_dir / "ai_agent.db")
    return ps.to_dict()


@router.put("/proactive-settings")
async def update_proactive_settings_endpoint(
    req: ProactiveSettingsUpdateRequest,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    updates = req.model_dump(exclude_none=True)
    try:
        saved = await save_proactive_announcement_settings(
            settings.data_dir / "ai_agent.db",
            updates,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="update_proactive_announcement_settings",
        risk_tier="high",
        outcome="executed",
        args_obj=updates,
        result_obj=saved.to_dict(),
    )
    return saved.to_dict()


@router.get("/config")
async def get_effective_station_config(
    station_id: str | None = Query(default=None, max_length=64),
    _caller: Principal = Depends(require_voice_station_or_owner),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    _ = station_id
    vs = await get_voice_station_settings(settings.data_dir / "ai_agent.db")
    return vs.to_dict()


@router.post("/heartbeat")
async def station_heartbeat(
    req: StationHeartbeatRequest,
    _caller: Principal = Depends(require_voice_station_or_owner),
    settings: Settings = Depends(get_settings),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
) -> dict[str, Any]:
    try:
        station = hub.report_heartbeat(
            station_id=req.station_id,
            room_area=req.room_area,
            listening_state=req.listening_state,
            mic_available=req.mic_available,
            speaker_available=req.speaker_available,
            active_wake_name=req.active_wake_name,
            active_stt_engine=req.active_stt_engine,
            active_tts_engine=req.active_tts_engine,
            input_devices=req.input_devices,
            output_devices=req.output_devices,
            active_conversation=req.active_conversation,
            last_error=req.last_error,
            last_heard_text=req.last_heard_text,
            last_wake_matched=req.last_wake_matched,
            last_reply_preview=req.last_reply_preview,
            last_heard_at=req.last_heard_at,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    vs = await get_voice_station_settings(settings.data_dir / "ai_agent.db")
    return {
        "station": station,
        "config_updated_at": vs.updated_at,
    }


@router.get("/stations")
async def list_stations(
    _owner: Principal = Depends(require_owner),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
) -> dict[str, Any]:
    return {"stations": hub.list_stations()}


@router.post("/test-speak")
async def test_speak(
    req: TestSpeakRequest,
    owner: Principal = Depends(require_owner),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        item = hub.enqueue_playback(
            req.station_id,
            req.text,
            kind="test_speak",
            ttl_seconds=req.ttl_seconds,
            privacy_scope="shared_room",
            metadata={"requested_by": owner.user_id},
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="voice_station_test_speak",
        risk_tier="low",
        outcome="executed",
        args_obj={"station_id": item["station_id"], "ttl_seconds": item["ttl_seconds"]},
        result_obj={"item_id": item["item_id"], "status": item["status"]},
        metadata={"station_id": item["station_id"], "item_id": item["item_id"]},
    )
    return {"status": "queued", "item": item}


@router.post("/test-announcement")
async def test_announcement(
    req: TestAnnouncementRequest | None = None,
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    engine: ProactiveAnnouncementEngine = Depends(get_proactive_engine),
) -> dict[str, Any]:
    body = req or TestAnnouncementRequest()
    ps = await get_proactive_announcement_settings(settings.data_dir / "ai_agent.db")
    device_id = (
        body.device_id.strip()
        if body.device_id and body.device_id.strip()
        else (
            ps.arrival_trigger_device_ids[0]
            if ps.arrival_trigger_device_ids
            else "shared:front_door"
        )
    )
    ext = device_id.partition(":")[2].lower() if ":" in device_id else device_id.lower()
    sim_state = "home" if ext.startswith("person.") else "on"
    sim_prev = "not_home" if ext.startswith("person.") else "off"

    try:
        result = await engine.evaluate_arrival(
            device_id=device_id,
            state=sim_state,
            previous_state=sim_prev,
            area=body.room_area,
            station_id=body.station_id,
            explicit_user_id=body.person_user_id,
            bypass_rules=not body.respect_rules,
            ttl_seconds=body.ttl_seconds,
            is_test=True,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    if result is None:
        return {
            "status": "suppressed",
            "outcome": "suppressed_non_arrival",
            "privacy_scope": "shared_room",
            "station_id": body.station_id or "",
            "target_user_id": None,
            "text": "",
            "item": None,
            "receipt_seq": None,
        }
    return result


@router.get("/stations/{station_id}/playback")
async def poll_station_playback(
    station_id: str,
    limit: int = Query(default=10, ge=1, le=64),
    _caller: Principal = Depends(require_voice_station_or_owner),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
) -> dict[str, Any]:
    try:
        items, dropped = hub.poll_playback(station_id, limit=limit)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return {
        "station_id": station_id,
        "items": items,
        "expired_dropped": dropped,
        "pending_mic_test": hub.peek_pending_mic_test(station_id),
    }


@router.post("/test-mic")
async def start_voice_station_mic_test(
    req: MicTestStartRequest | None = None,
    _owner: Principal = Depends(require_owner),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
) -> dict[str, Any]:
    body = req or MicTestStartRequest()
    try:
        test = hub.enqueue_mic_test(
            body.station_id,
            duration_seconds=body.duration_seconds,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return {"status": "queued", "test": test}


@router.get("/test-mic/{test_id}")
async def get_voice_station_mic_test(
    test_id: str,
    _owner: Principal = Depends(require_owner),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
) -> dict[str, Any]:
    test = hub.get_mic_test(test_id)
    if test is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mic test '{test_id}' not found",
        )
    return {"test": test}


@router.post("/stations/{station_id}/mic-tests/{test_id}")
async def report_voice_station_mic_test(
    station_id: str,
    test_id: str,
    req: MicTestReportRequest,
    _caller: Principal = Depends(require_voice_station_or_owner),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
) -> dict[str, Any]:
    try:
        test = hub.update_mic_test(
            station_id,
            test_id,
            status=req.status,
            peak_level=req.peak_level,
            rms_level=req.rms_level,
            max_vad_prob=req.max_vad_prob,
            transcript=req.transcript,
            stt_latency_ms=req.stt_latency_ms,
            stt_engine=req.stt_engine,
            wake_name=req.wake_name,
            wake_matched=req.wake_matched,
            matched_phrase=req.matched_phrase,
            error=req.error,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    if test is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mic test '{test_id}' not found for station '{station_id}'",
        )
    return {"status": test["status"], "test": test}


@router.post("/stations/{station_id}/playback/{item_id}/ack")
async def ack_station_playback(
    station_id: str,
    item_id: str,
    req: PlaybackAckRequest | None = None,
    _caller: Principal = Depends(require_voice_station_or_owner),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
) -> dict[str, Any]:
    ack_status = req.status if req is not None else "played"
    try:
        item = hub.ack_playback(station_id, item_id, ack_status=ack_status)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Playback item '{item_id}' not found for station '{station_id}'",
        )
    return {"status": "acked", "item": item}


@router.post("/turn")
async def voice_station_turn(
    req: VoiceStationTurnRequest,
    request: Request,
    _caller: Principal = Depends(require_voice_station_or_owner),
    settings: Settings = Depends(get_settings),
    hub: VoiceStationHub = Depends(get_voice_station_hub),
    chat_client: Any = Depends(get_chat_client),
    retriever: KnowledgeRetriever = Depends(get_knowledge_retriever),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    approval_store: ApprovalStore = Depends(get_approval_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
    session_store: SessionStore = Depends(get_session_store),
) -> Any:
    resolved_area = req.room_area.strip()
    if not resolved_area:
        try:
            station_info = hub.get_station(req.station_id)
            if station_info:
                resolved_area = str(station_info.get("room_area") or "")
        except ValueError:
            pass

    try:
        result = await run_shared_room_turn(
            station_id=req.station_id,
            transcript=req.transcript,
            room_area=resolved_area,
            session_id=req.session_id,
            weather_summary=latest_weather_summary_from_state(request.app.state),
            settings=settings,
            chat_client=chat_client,
            retriever=retriever,
            bridge_store=bridge_store,
            approval_store=approval_store,
            ledger=ledger,
            session_store=session_store,
        )
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    payload = result.to_dict()
    if result.status == "pending_approval":
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=payload)
    return payload

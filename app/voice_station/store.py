from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from app.core.config import validate_user_id
from app.memory.db import connect_db, init_db, run_db

VOICE_STATION_SETTINGS_KEY = "voice_station_settings"

VoiceLanguage = Literal["vi", "en", "auto"]
SttModel = Literal["sherpa-vi", "small", "base", "tiny"]
TtsEngine = Literal["piper", "edge_tts"]

VALID_LANGUAGES: frozenset[str] = frozenset({"vi", "en", "auto"})
VALID_STT_MODELS: frozenset[str] = frozenset({"sherpa-vi", "small", "base", "tiny"})
VALID_TTS_ENGINES: frozenset[str] = frozenset({"piper", "edge_tts"})

DEFAULT_WAKE_NAME = "Aegis"
DEFAULT_STT_MODEL: SttModel = "sherpa-vi"
DEFAULT_TTS_VOICE = "vi_VN-vais1000-medium"
DEFAULT_VAD_THRESHOLD = 0.5


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _clean_wake_name(raw: str) -> str:
    cleaned = " ".join(str(raw or "").split()).strip()
    if not cleaned:
        raise ValueError("wake_name must not be empty")
    if len(cleaned) > 64:
        raise ValueError("wake_name must be at most 64 characters")
    return cleaned


def _clean_wake_aliases(raw_aliases: Sequence[str] | None) -> list[str]:
    if raw_aliases is None:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw_aliases:
        cleaned = " ".join(str(item or "").split()).strip()
        if not cleaned:
            continue
        if len(cleaned) > 64:
            raise ValueError("Each wake_aliases entry must be at most 64 characters")
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    if len(result) > 32:
        raise ValueError("wake_aliases supports at most 32 entries")
    return result


def _clean_choice(raw: str, valid: frozenset[str], field_name: str) -> str:
    cleaned = str(raw or "").strip().lower()
    if cleaned not in valid:
        allowed = ", ".join(sorted(valid))
        raise ValueError(f"Invalid {field_name} '{raw}': expected one of {allowed}")
    return cleaned


def _clean_vad_threshold(raw: float) -> float:
    if isinstance(raw, bool):
        raise ValueError("vad_threshold must be a number between 0.05 and 0.95")
    val = float(raw)
    if not math.isfinite(val) or val < 0.05 or val > 0.95:
        raise ValueError("vad_threshold must be between 0.05 and 0.95")
    return round(val, 4)


def _clean_tts_voice(raw: Any) -> str:
    cleaned = str(raw or "").strip()
    if len(cleaned) > 128:
        raise ValueError("tts_voice must be at most 128 characters")
    if not cleaned:
        return ""
    if ".." in cleaned or any(ch in cleaned for ch in ("/", "\\", ":", "\x00")):
        raise ValueError(
            "Invalid tts_voice: path separators, drive letters, and '..' traversal are not allowed"
        )
    return cleaned


@dataclass(frozen=True, slots=True)
class VoiceStationSettings:
    enabled: bool = True
    wake_name: str = DEFAULT_WAKE_NAME
    wake_aliases: tuple[str, ...] = field(default_factory=tuple)
    language: VoiceLanguage = "vi"
    stt_model: SttModel = DEFAULT_STT_MODEL
    tts_engine: TtsEngine = "piper"
    tts_voice: str = DEFAULT_TTS_VOICE
    input_device: str = ""
    output_device: str = ""
    vad_threshold: float = DEFAULT_VAD_THRESHOLD
    barge_in_enabled: bool = True
    source: Literal["default", "database"] = "default"
    updated_at: str = ""

    def __post_init__(self) -> None:
        _clean_tts_voice(self.tts_voice)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "wake_name": self.wake_name,
            "wake_aliases": list(self.wake_aliases),
            "language": self.language,
            "stt_model": self.stt_model,
            "tts_engine": self.tts_engine,
            "tts_voice": self.tts_voice,
            "input_device": self.input_device,
            "output_device": self.output_device,
            "vad_threshold": self.vad_threshold,
            "barge_in_enabled": self.barge_in_enabled,
            "source": self.source,
            "updated_at": self.updated_at,
        }


def _from_persisted_dict(data: dict[str, Any], updated_at: str) -> VoiceStationSettings:
    raw_wake = data.get("wake_name", DEFAULT_WAKE_NAME)
    try:
        wake_name = _clean_wake_name(str(raw_wake))
    except ValueError:
        wake_name = DEFAULT_WAKE_NAME

    raw_aliases = data.get("wake_aliases")
    aliases_list = (
        _clean_wake_aliases(raw_aliases)
        if isinstance(raw_aliases, list)
        else []
    )
    raw_lang = str(data.get("language", "vi")).strip().lower()
    language: VoiceLanguage = raw_lang if raw_lang in VALID_LANGUAGES else "vi"  # type: ignore[assignment]
    raw_stt = str(data.get("stt_model", DEFAULT_STT_MODEL)).strip().lower()
    stt_model: SttModel = raw_stt if raw_stt in VALID_STT_MODELS else DEFAULT_STT_MODEL  # type: ignore[assignment]
    raw_tts = str(data.get("tts_engine", "piper")).strip().lower()
    tts_engine: TtsEngine = raw_tts if raw_tts in VALID_TTS_ENGINES else "piper"  # type: ignore[assignment]

    try:
        vad_threshold = _clean_vad_threshold(float(data.get("vad_threshold", DEFAULT_VAD_THRESHOLD)))
    except (TypeError, ValueError):
        vad_threshold = DEFAULT_VAD_THRESHOLD

    try:
        tts_voice = _clean_tts_voice(data.get("tts_voice", DEFAULT_TTS_VOICE))
    except ValueError:
        tts_voice = DEFAULT_TTS_VOICE

    return VoiceStationSettings(
        enabled=bool(data.get("enabled", True)),
        wake_name=wake_name,
        wake_aliases=tuple(aliases_list),
        language=language,
        stt_model=stt_model,
        tts_engine=tts_engine,
        tts_voice=tts_voice,
        input_device=str(data.get("input_device", "") or "").strip()[:256],
        output_device=str(data.get("output_device", "") or "").strip()[:256],
        vad_threshold=vad_threshold,
        barge_in_enabled=bool(data.get("barge_in_enabled", True)),
        source="database",
        updated_at=updated_at,
    )


def get_voice_station_settings_sync(db_path: Path) -> VoiceStationSettings:
    if db_path.is_file():
        with connect_db(db_path) as conn:
            table_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='system_settings'"
            ).fetchone()
            if table_exists is not None:
                row = conn.execute(
                    "SELECT value_json, updated_at FROM system_settings WHERE key = ?",
                    (VOICE_STATION_SETTINGS_KEY,),
                ).fetchone()
                if row is not None:
                    raw = json.loads(str(row["value_json"]) or "{}")
                    if isinstance(raw, dict):
                        return _from_persisted_dict(raw, str(row["updated_at"] or ""))
    return VoiceStationSettings()


async def get_voice_station_settings(db_path: Path) -> VoiceStationSettings:
    return await run_db(get_voice_station_settings_sync, db_path)


async def save_voice_station_settings(
    db_path: Path,
    updates: dict[str, Any],
) -> VoiceStationSettings:
    current = await get_voice_station_settings(db_path)
    merged = current.to_dict()
    merged.update(updates)

    enabled = bool(merged["enabled"])
    wake_name = _clean_wake_name(str(merged["wake_name"]))
    wake_aliases = _clean_wake_aliases(merged.get("wake_aliases"))
    language = _clean_choice(str(merged["language"]), VALID_LANGUAGES, "language")
    stt_model = _clean_choice(str(merged["stt_model"]), VALID_STT_MODELS, "stt_model")
    tts_engine = _clean_choice(str(merged["tts_engine"]), VALID_TTS_ENGINES, "tts_engine")
    tts_voice = _clean_tts_voice(merged.get("tts_voice", DEFAULT_TTS_VOICE))
    input_device = str(merged.get("input_device", "") or "").strip()
    if len(input_device) > 256:
        raise ValueError("input_device must be at most 256 characters")
    output_device = str(merged.get("output_device", "") or "").strip()
    if len(output_device) > 256:
        raise ValueError("output_device must be at most 256 characters")
    vad_threshold = _clean_vad_threshold(merged["vad_threshold"])
    barge_in_enabled = bool(merged["barge_in_enabled"])

    now_iso = _utc_now_iso()
    persisted = {
        "enabled": enabled,
        "wake_name": wake_name,
        "wake_aliases": wake_aliases,
        "language": language,
        "stt_model": stt_model,
        "tts_engine": tts_engine,
        "tts_voice": tts_voice,
        "input_device": input_device,
        "output_device": output_device,
        "vad_threshold": vad_threshold,
        "barge_in_enabled": barge_in_enabled,
    }
    payload_json = json.dumps(persisted, ensure_ascii=False)

    def _save() -> None:
        init_db(db_path)
        with connect_db(db_path) as conn:
            conn.execute(
                """
                INSERT INTO system_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (VOICE_STATION_SETTINGS_KEY, payload_json, now_iso),
            )
            conn.commit()

    await run_db(_save)
    return VoiceStationSettings(
        enabled=enabled,
        wake_name=wake_name,
        wake_aliases=tuple(wake_aliases),
        language=language,  # type: ignore[arg-type]
        stt_model=stt_model,  # type: ignore[arg-type]
        tts_engine=tts_engine,  # type: ignore[arg-type]
        tts_voice=tts_voice,
        input_device=input_device,
        output_device=output_device,
        vad_threshold=vad_threshold,
        barge_in_enabled=barge_in_enabled,
        source="database",
        updated_at=now_iso,
    )


DEFAULT_STATION_ONLINE_TTL_SECONDS = 60.0
DEFAULT_PLAYBACK_TTL_SECONDS = 90.0
MIN_PLAYBACK_TTL_SECONDS = 5.0
MAX_PLAYBACK_TTL_SECONDS = 600.0
DEFAULT_STATION_ID = "living_room"
MAX_QUEUE_PER_STATION = 64
MAX_LIVE_PREVIEW_CHARS = 240

PlaybackKind = Literal["test_speak", "proactive_announcement", "reply", "system"]
PlaybackAckStatus = Literal["played", "dropped_expired", "cancelled"]
VALID_PLAYBACK_KINDS: frozenset[str] = frozenset(
    {"test_speak", "proactive_announcement", "reply", "system"}
)
VALID_ACK_STATUSES: frozenset[str] = frozenset(
    {"played", "dropped_expired", "cancelled"}
)
StationListeningState = Literal[
    "idle",
    "listening",
    "processing",
    "speaking",
    "muted",
    "degraded",
    "offline",
]
VALID_LISTENING_STATES: frozenset[str] = frozenset(
    {"idle", "listening", "processing", "speaking", "muted", "degraded", "offline"}
)


def validate_station_id(raw: str) -> str:
    clean = str(raw or "").strip()
    if not clean:
        raise ValueError("station_id must not be empty")
    return validate_user_id(clean)


def _epoch_to_utc_iso(epoch_seconds: float) -> str:
    return (
        datetime.fromtimestamp(epoch_seconds, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _normalize_audio_devices(raw: Sequence[dict[str, Any]] | None) -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        dev_id = str(item.get("id", "") or "").strip()[:128]
        name = str(item.get("name", "") or "").strip()[:200]
        if not dev_id and not name:
            continue
        devices.append(
            {
                "id": dev_id or name,
                "name": name or dev_id,
                "is_default": bool(item.get("is_default", False)),
            }
        )
        if len(devices) >= 64:
            break
    return devices


@dataclass(slots=True)
class StationRecord:
    station_id: str
    room_area: str
    listening_state: StationListeningState
    mic_available: bool
    speaker_available: bool
    active_wake_name: str
    active_stt_engine: str
    active_tts_engine: str
    input_devices: list[dict[str, Any]]
    output_devices: list[dict[str, Any]]
    active_conversation: bool
    last_error: str
    last_seen_epoch: float
    last_seen_at: str
    last_heard_text: str = ""
    last_wake_matched: bool | None = None
    last_reply_preview: str = ""
    last_heard_at: str = ""


@dataclass(slots=True)
class PlaybackQueueItem:
    item_id: str
    station_id: str
    text: str
    kind: PlaybackKind
    priority: int
    privacy_scope: str
    metadata: dict[str, Any]
    created_epoch: float
    expires_epoch: float
    ttl_seconds: float
    created_at: str
    expires_at: str
    status: str = "queued"

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "station_id": self.station_id,
            "text": self.text,
            "kind": self.kind,
            "priority": self.priority,
            "privacy_scope": self.privacy_scope,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "ttl_seconds": self.ttl_seconds,
            "status": self.status,
        }


@dataclass(slots=True)
class MicTestRecord:
    test_id: str
    station_id: str
    duration_seconds: float
    created_epoch: float
    expires_epoch: float
    created_at: str
    status: str = "queued"
    completed_at: str = ""
    peak_level: float = 0.0
    rms_level: float = 0.0
    max_vad_prob: float = 0.0
    transcript: str = ""
    stt_latency_ms: int = 0
    stt_engine: str = ""
    wake_name: str = ""
    wake_matched: bool | None = None
    matched_phrase: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "test_id": self.test_id,
            "station_id": self.station_id,
            "duration_seconds": self.duration_seconds,
            "status": self.status,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "peak_level": round(self.peak_level, 4),
            "rms_level": round(self.rms_level, 4),
            "max_vad_prob": round(self.max_vad_prob, 4),
            "transcript": self.transcript,
            "stt_latency_ms": self.stt_latency_ms,
            "stt_engine": self.stt_engine,
            "wake_name": self.wake_name,
            "wake_matched": self.wake_matched,
            "matched_phrase": self.matched_phrase,
            "error": self.error,
        }


# shortcut: single-process in-memory station registry/queue, upgrade to SQLite/Redis if running multi-worker Assistant Core
class VoiceStationHub:
    """In-memory multi-room station registry and per-station playback queue."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        online_ttl_seconds: float = DEFAULT_STATION_ONLINE_TTL_SECONDS,
    ) -> None:
        self._clock: Callable[[], float] = clock if callable(clock) else time.time
        self.online_ttl_seconds = max(5.0, float(online_ttl_seconds))
        self._stations: dict[str, StationRecord] = {}
        self._queues: dict[str, list[PlaybackQueueItem]] = {}
        self._mic_tests: dict[str, MicTestRecord] = {}

    def now(self) -> float:
        return float(self._clock())

    def report_heartbeat(
        self,
        *,
        station_id: str,
        room_area: str = "",
        listening_state: str = "idle",
        mic_available: bool = True,
        speaker_available: bool = True,
        active_wake_name: str = DEFAULT_WAKE_NAME,
        active_stt_engine: str = "",
        active_tts_engine: str = "",
        input_devices: Sequence[dict[str, Any]] | None = None,
        output_devices: Sequence[dict[str, Any]] | None = None,
        active_conversation: bool = False,
        last_error: str = "",
        last_heard_text: str = "",
        last_wake_matched: bool | None = None,
        last_reply_preview: str = "",
        last_heard_at: str = "",
    ) -> dict[str, Any]:
        clean_id = validate_station_id(station_id)
        clean_state = str(listening_state or "idle").strip().lower()
        if clean_state not in VALID_LISTENING_STATES:
            raise ValueError(f"Invalid listening_state '{listening_state}'")
        now_epoch = self.now()
        clean_heard = " ".join(str(last_heard_text or "").split()).strip()[:MAX_LIVE_PREVIEW_CHARS]
        clean_reply = " ".join(str(last_reply_preview or "").split()).strip()[:MAX_LIVE_PREVIEW_CHARS]
        clean_heard_at = str(last_heard_at or "").strip()[:64]
        record = StationRecord(
            station_id=clean_id,
            room_area=str(room_area or "").strip()[:120],
            listening_state=clean_state,  # type: ignore[arg-type]
            mic_available=bool(mic_available),
            speaker_available=bool(speaker_available),
            active_wake_name=str(active_wake_name or "").strip()[:64],
            active_stt_engine=str(active_stt_engine or "").strip()[:80],
            active_tts_engine=str(active_tts_engine or "").strip()[:80],
            input_devices=_normalize_audio_devices(input_devices),
            output_devices=_normalize_audio_devices(output_devices),
            active_conversation=bool(active_conversation),
            last_error=str(last_error or "").strip()[:300],
            last_seen_epoch=now_epoch,
            last_seen_at=_epoch_to_utc_iso(now_epoch),
            last_heard_text=clean_heard,
            last_wake_matched=None if last_wake_matched is None else bool(last_wake_matched),
            last_reply_preview=clean_reply,
            last_heard_at=clean_heard_at,
        )
        self._stations[clean_id] = record
        return self._serialize_station(record, now_epoch)

    def _serialize_station(self, rec: StationRecord, now_epoch: float) -> dict[str, Any]:
        online = (now_epoch - rec.last_seen_epoch) <= self.online_ttl_seconds
        self._prune_expired(rec.station_id, now_epoch)
        pending_count = len(self._queues.get(rec.station_id, ()))
        return {
            "station_id": rec.station_id,
            "room_area": rec.room_area,
            "online": online,
            "listening_state": rec.listening_state if online else "offline",
            "mic_available": rec.mic_available,
            "speaker_available": rec.speaker_available,
            "active_wake_name": rec.active_wake_name,
            "active_stt_engine": rec.active_stt_engine,
            "active_tts_engine": rec.active_tts_engine,
            "input_devices": list(rec.input_devices),
            "output_devices": list(rec.output_devices),
            "active_conversation": rec.active_conversation if online else False,
            "last_error": rec.last_error,
            "last_seen_at": rec.last_seen_at,
            "last_heard_text": rec.last_heard_text,
            "last_wake_matched": rec.last_wake_matched,
            "last_reply_preview": rec.last_reply_preview,
            "last_heard_at": rec.last_heard_at,
            "pending_playback_count": pending_count,
        }

    def resolve_target_station_id(self, station_id: str | None = None) -> str:
        if station_id and station_id.strip():
            return validate_station_id(station_id)
        now_epoch = self.now()
        for sid, rec in sorted(self._stations.items()):
            if (now_epoch - rec.last_seen_epoch) <= self.online_ttl_seconds:
                return sid
        if self._stations:
            return sorted(self._stations.keys())[0]
        return DEFAULT_STATION_ID

    def _prune_expired(self, station_id: str, now_epoch: float) -> int:
        queue = self._queues.get(station_id)
        if not queue:
            return 0
        kept: list[PlaybackQueueItem] = []
        dropped = 0
        for item in queue:
            if item.expires_epoch <= now_epoch:
                dropped += 1
            else:
                kept.append(item)
        if kept:
            self._queues[station_id] = kept
        else:
            self._queues.pop(station_id, None)
        return dropped

    def enqueue_playback(
        self,
        station_id: str | None,
        text: str,
        *,
        kind: PlaybackKind = "test_speak",
        ttl_seconds: float = DEFAULT_PLAYBACK_TTL_SECONDS,
        priority: int = 0,
        privacy_scope: str = "shared_room",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        target_sid = self.resolve_target_station_id(station_id)
        clean_text = " ".join(str(text or "").split()).strip()
        if not clean_text:
            raise ValueError("Playback text must not be empty")
        if len(clean_text) > 2000:
            raise ValueError("Playback text must be at most 2000 characters")
        clean_kind = str(kind or "test_speak").strip().lower()
        if clean_kind not in VALID_PLAYBACK_KINDS:
            raise ValueError(f"Invalid playback kind '{kind}'")
        if isinstance(ttl_seconds, bool):
            raise ValueError("ttl_seconds must be numeric")
        ttl = float(ttl_seconds)
        if not math.isfinite(ttl) or ttl < MIN_PLAYBACK_TTL_SECONDS or ttl > MAX_PLAYBACK_TTL_SECONDS:
            raise ValueError(
                f"ttl_seconds must be between {int(MIN_PLAYBACK_TTL_SECONDS)} and {int(MAX_PLAYBACK_TTL_SECONDS)}"
            )

        now_epoch = self.now()
        self._prune_expired(target_sid, now_epoch)
        expires_epoch = now_epoch + ttl
        item = PlaybackQueueItem(
            item_id=f"pb_{uuid4().hex[:10]}",
            station_id=target_sid,
            text=clean_text,
            kind=clean_kind,  # type: ignore[arg-type]
            priority=int(priority),
            privacy_scope=str(privacy_scope or "shared_room").strip()[:64],
            metadata=dict(metadata) if metadata else {},
            created_epoch=now_epoch,
            expires_epoch=expires_epoch,
            ttl_seconds=ttl,
            created_at=_epoch_to_utc_iso(now_epoch),
            expires_at=_epoch_to_utc_iso(expires_epoch),
        )
        queue = self._queues.setdefault(target_sid, [])
        queue.append(item)
        if len(queue) > MAX_QUEUE_PER_STATION:
            del queue[:-MAX_QUEUE_PER_STATION]
        return item.to_dict()

    def poll_playback(
        self,
        station_id: str,
        *,
        limit: int = 10,
    ) -> tuple[list[dict[str, Any]], int]:
        clean_id = validate_station_id(station_id)
        now_epoch = self.now()
        dropped = self._prune_expired(clean_id, now_epoch)
        capped = max(1, min(int(limit), MAX_QUEUE_PER_STATION))
        items = list(self._queues.get(clean_id, ()))
        items.sort(key=lambda x: (-x.priority, x.created_epoch))
        return [i.to_dict() for i in items[:capped]], dropped

    def ack_playback(
        self,
        station_id: str,
        item_id: str,
        *,
        ack_status: str = "played",
    ) -> dict[str, Any] | None:
        clean_id = validate_station_id(station_id)
        clean_status = str(ack_status or "played").strip().lower()
        if clean_status not in VALID_ACK_STATUSES:
            raise ValueError(f"Invalid ack status '{ack_status}'")
        queue = self._queues.get(clean_id)
        if not queue:
            return None
        for idx, item in enumerate(queue):
            if item.item_id == item_id:
                popped = queue.pop(idx)
                if not queue:
                    self._queues.pop(clean_id, None)
                popped.status = clean_status
                return popped.to_dict()
        return None

    def enqueue_mic_test(
        self,
        station_id: str | None = None,
        *,
        duration_seconds: float = 4.0,
        ttl_seconds: float = 30.0,
    ) -> dict[str, Any]:
        target_sid = self.resolve_target_station_id(station_id)
        dur = float(duration_seconds)
        if not math.isfinite(dur) or dur < 1.5 or dur > 8.0:
            raise ValueError("duration_seconds must be between 1.5 and 8.0")
        now_epoch = self.now()
        for rec in self._mic_tests.values():
            if rec.station_id == target_sid and rec.status == "queued":
                rec.status = "expired"
        test = MicTestRecord(
            test_id=f"mt_{uuid4().hex[:10]}",
            station_id=target_sid,
            duration_seconds=dur,
            created_epoch=now_epoch,
            expires_epoch=now_epoch + max(5.0, float(ttl_seconds)),
            created_at=_epoch_to_utc_iso(now_epoch),
        )
        self._mic_tests[test.test_id] = test
        if len(self._mic_tests) > 64:
            oldest_key = next(iter(self._mic_tests))
            self._mic_tests.pop(oldest_key, None)
        return test.to_dict()

    def _expire_mic_test_if_needed(self, rec: MicTestRecord, now_epoch: float) -> None:
        if rec.status in ("queued", "recording") and rec.expires_epoch <= now_epoch:
            rec.status = "expired"
            rec.error = rec.error or "Voice Station did not respond before mic test expired."

    def get_mic_test(self, test_id: str) -> dict[str, Any] | None:
        rec = self._mic_tests.get(str(test_id or "").strip())
        if rec is None:
            return None
        self._expire_mic_test_if_needed(rec, self.now())
        return rec.to_dict()

    def peek_pending_mic_test(self, station_id: str) -> dict[str, Any] | None:
        clean_id = validate_station_id(station_id)
        now_epoch = self.now()
        for rec in reversed(list(self._mic_tests.values())):
            if rec.station_id != clean_id:
                continue
            self._expire_mic_test_if_needed(rec, now_epoch)
            if rec.status == "queued":
                return rec.to_dict()
        return None

    def update_mic_test(
        self,
        station_id: str,
        test_id: str,
        *,
        status: str,
        peak_level: float = 0.0,
        rms_level: float = 0.0,
        max_vad_prob: float = 0.0,
        transcript: str = "",
        stt_latency_ms: int = 0,
        stt_engine: str = "",
        wake_name: str = "",
        wake_matched: bool | None = None,
        matched_phrase: str = "",
        error: str = "",
    ) -> dict[str, Any] | None:
        clean_id = validate_station_id(station_id)
        clean_status = str(status or "").strip().lower()
        if clean_status not in ("recording", "completed", "failed"):
            raise ValueError(f"Invalid mic test status '{status}'")
        rec = self._mic_tests.get(str(test_id or "").strip())
        if rec is None or rec.station_id != clean_id:
            return None
        now_epoch = self.now()
        rec.status = clean_status
        if clean_status == "recording":
            rec.expires_epoch = max(rec.expires_epoch, now_epoch + rec.duration_seconds + 20.0)
        else:
            rec.completed_at = _epoch_to_utc_iso(now_epoch)
            rec.peak_level = max(0.0, min(1.0, float(peak_level)))
            rec.rms_level = max(0.0, min(1.0, float(rms_level)))
            rec.max_vad_prob = max(0.0, min(1.0, float(max_vad_prob)))
            rec.transcript = " ".join(str(transcript or "").split()).strip()[:MAX_LIVE_PREVIEW_CHARS]
            rec.stt_latency_ms = max(0, int(stt_latency_ms))
            rec.stt_engine = str(stt_engine or "").strip()[:80]
            rec.wake_name = str(wake_name or "").strip()[:64]
            rec.wake_matched = wake_matched
            rec.matched_phrase = str(matched_phrase or "").strip()[:64]
            rec.error = str(error or "").strip()[:300]
        return rec.to_dict()

    def get_station(self, station_id: str) -> dict[str, Any] | None:
        clean_id = validate_station_id(station_id)
        rec = self._stations.get(clean_id)
        if rec is None:
            return None
        return self._serialize_station(rec, self.now())

    def list_stations(self) -> list[dict[str, Any]]:
        now_epoch = self.now()
        return [
            self._serialize_station(rec, now_epoch)
            for _, rec in sorted(self._stations.items())
        ]

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from app.core.config import validate_user_id
from app.memory.db import connect_db, init_db, run_db

PROACTIVE_ANNOUNCEMENT_SETTINGS_KEY = "proactive_announcement_settings"

DEFAULT_QUIET_HOURS_START = "22:00"
DEFAULT_QUIET_HOURS_END = "07:00"
DEFAULT_COOLDOWN_SECONDS = 300
MAX_COOLDOWN_SECONDS = 86400
MAX_TRIGGER_DEVICES = 128

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_PERSON_ENTITY_REF_RE = re.compile(
    r"^(?:[A-Za-z0-9_-]{1,64}:)?person\.[A-Za-z0-9_][A-Za-z0-9_.-]*$",
    re.IGNORECASE,
)


def latest_weather_summary_from_state(state: Any) -> str:
    cache = getattr(state, "weather_cache", None)
    if not cache:
        return ""
    try:
        latest = next(reversed(cache.values()))
        snap = latest.snapshot
        loc = f" tại {snap.location_name}" if snap.location_name else ""
        return (
            f"{snap.temperature_c}°C{loc}, {snap.condition_label}, "
            f"độ ẩm {snap.humidity_percent}%"
        )
    except Exception:  # noqa: BLE001
        return ""


def _is_person_entity_ref(raw: Any) -> bool:
    text = str(raw or "").strip()
    return bool(text and len(text) <= 160 and _PERSON_ENTITY_REF_RE.fullmatch(text))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _clean_hhmm(raw: str, field_name: str) -> str:
    text = str(raw or "").strip()
    if not _HHMM_RE.fullmatch(text):
        raise ValueError(f"Invalid {field_name} '{raw}': expected 24-hour HH:MM (00:00..23:59)")
    return text


def _clean_cooldown_seconds(raw: Any) -> int:
    if isinstance(raw, bool):
        raise ValueError("announcement_cooldown_seconds must be an integer between 0 and 86400")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("announcement_cooldown_seconds must be an integer between 0 and 86400") from exc
    if val < 0 or val > MAX_COOLDOWN_SECONDS:
        raise ValueError(f"announcement_cooldown_seconds must be between 0 and {MAX_COOLDOWN_SECONDS}")
    return val


def _clean_device_ref(raw: Any, field_name: str) -> str:
    text = str(raw or "").strip()
    if not text:
        raise ValueError(f"{field_name} entry must not be empty")
    if len(text) > 160 or any(ch.isspace() for ch in text):
        raise ValueError(f"Invalid {field_name} entry '{raw}'")
    return text


def _clean_trigger_device_ids(raw: Sequence[str] | None) -> list[str]:
    if raw is None:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        cleaned = _clean_device_ref(item, "arrival_trigger_device_ids")
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    if len(result) > MAX_TRIGGER_DEVICES:
        raise ValueError(f"arrival_trigger_device_ids supports at most {MAX_TRIGGER_DEVICES} entries")
    return result


def _clean_person_user_mappings(raw: Mapping[str, str] | None) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("person_user_mappings must be an object mapping entity/device ID to user_id")
    cleaned: dict[str, str] = {}
    for entity_key, uid_val in raw.items():
        clean_entity = _clean_device_ref(entity_key, "person_user_mappings key")
        if not _is_person_entity_ref(clean_entity):
            raise ValueError(
                f"Invalid person_user_mappings key '{entity_key}': only 'person.<slug>' or '<bridge_id>:person.<slug>' entities are allowed"
            )
        clean_uid = validate_user_id(str(uid_val or "").strip())
        cleaned[clean_entity] = clean_uid
    if len(cleaned) > MAX_TRIGGER_DEVICES:
        raise ValueError(f"person_user_mappings supports at most {MAX_TRIGGER_DEVICES} entries")
    return cleaned


def _clean_allow_spoken_briefing(raw: Mapping[str, bool] | None) -> dict[str, bool]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("allow_spoken_briefing_on_arrival must be an object mapping user_id to boolean")
    cleaned: dict[str, bool] = {}
    for uid_key, flag in raw.items():
        clean_uid = validate_user_id(str(uid_key or "").strip())
        if not isinstance(flag, bool):
            raise ValueError(f"allow_spoken_briefing_on_arrival['{clean_uid}'] must be a boolean")
        cleaned[clean_uid] = flag
    if len(cleaned) > MAX_TRIGGER_DEVICES:
        raise ValueError(f"allow_spoken_briefing_on_arrival supports at most {MAX_TRIGGER_DEVICES} entries")
    return cleaned


@dataclass(frozen=True, slots=True)
class ProactiveAnnouncementSettings:
    proactive_enabled: bool = True
    quiet_hours_start: str = DEFAULT_QUIET_HOURS_START
    quiet_hours_end: str = DEFAULT_QUIET_HOURS_END
    announcement_cooldown_seconds: int = DEFAULT_COOLDOWN_SECONDS
    arrival_trigger_device_ids: tuple[str, ...] = field(default_factory=tuple)
    person_user_mappings: dict[str, str] = field(default_factory=dict)
    allow_spoken_briefing_on_arrival: dict[str, bool] = field(default_factory=dict)
    source: Literal["default", "database"] = "default"
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "proactive_enabled": self.proactive_enabled,
            "quiet_hours_start": self.quiet_hours_start,
            "quiet_hours_end": self.quiet_hours_end,
            "announcement_cooldown_seconds": self.announcement_cooldown_seconds,
            "arrival_trigger_device_ids": list(self.arrival_trigger_device_ids),
            "person_user_mappings": dict(self.person_user_mappings),
            "allow_spoken_briefing_on_arrival": dict(self.allow_spoken_briefing_on_arrival),
            "source": self.source,
            "updated_at": self.updated_at,
        }


def _from_persisted_proactive_dict(
    data: dict[str, Any],
    updated_at: str,
) -> ProactiveAnnouncementSettings:
    try:
        quiet_start = _clean_hhmm(
            str(data.get("quiet_hours_start", DEFAULT_QUIET_HOURS_START)),
            "quiet_hours_start",
        )
    except ValueError:
        quiet_start = DEFAULT_QUIET_HOURS_START
    try:
        quiet_end = _clean_hhmm(
            str(data.get("quiet_hours_end", DEFAULT_QUIET_HOURS_END)),
            "quiet_hours_end",
        )
    except ValueError:
        quiet_end = DEFAULT_QUIET_HOURS_END
    try:
        cooldown = _clean_cooldown_seconds(
            data.get("announcement_cooldown_seconds", DEFAULT_COOLDOWN_SECONDS)
        )
    except ValueError:
        cooldown = DEFAULT_COOLDOWN_SECONDS
    try:
        triggers = (
            _clean_trigger_device_ids(data.get("arrival_trigger_device_ids"))
            if isinstance(data.get("arrival_trigger_device_ids"), list)
            else []
        )
    except ValueError:
        triggers = []
    try:
        mappings = (
            _clean_person_user_mappings(data.get("person_user_mappings"))
            if isinstance(data.get("person_user_mappings"), dict)
            else {}
        )
    except ValueError:
        mappings = {}
    try:
        opt_ins = (
            _clean_allow_spoken_briefing(data.get("allow_spoken_briefing_on_arrival"))
            if isinstance(data.get("allow_spoken_briefing_on_arrival"), dict)
            else {}
        )
    except ValueError:
        opt_ins = {}

    return ProactiveAnnouncementSettings(
        proactive_enabled=bool(data.get("proactive_enabled", True)),
        quiet_hours_start=quiet_start,
        quiet_hours_end=quiet_end,
        announcement_cooldown_seconds=cooldown,
        arrival_trigger_device_ids=tuple(triggers),
        person_user_mappings=mappings,
        allow_spoken_briefing_on_arrival=opt_ins,
        source="database",
        updated_at=updated_at,
    )


def get_proactive_announcement_settings_sync(db_path: Path) -> ProactiveAnnouncementSettings:
    if db_path.is_file():
        with connect_db(db_path) as conn:
            table_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='system_settings'"
            ).fetchone()
            if table_exists is not None:
                row = conn.execute(
                    "SELECT value_json, updated_at FROM system_settings WHERE key = ?",
                    (PROACTIVE_ANNOUNCEMENT_SETTINGS_KEY,),
                ).fetchone()
                if row is not None:
                    raw = json.loads(str(row["value_json"]) or "{}")
                    if isinstance(raw, dict):
                        return _from_persisted_proactive_dict(raw, str(row["updated_at"] or ""))
    return ProactiveAnnouncementSettings()


async def get_proactive_announcement_settings(db_path: Path) -> ProactiveAnnouncementSettings:
    return await run_db(get_proactive_announcement_settings_sync, db_path)


async def save_proactive_announcement_settings(
    db_path: Path,
    updates: dict[str, Any],
) -> ProactiveAnnouncementSettings:
    current = await get_proactive_announcement_settings(db_path)
    merged = current.to_dict()
    merged.update(updates)

    proactive_enabled = bool(merged["proactive_enabled"])
    quiet_start = _clean_hhmm(str(merged["quiet_hours_start"]), "quiet_hours_start")
    quiet_end = _clean_hhmm(str(merged["quiet_hours_end"]), "quiet_hours_end")
    cooldown = _clean_cooldown_seconds(merged["announcement_cooldown_seconds"])
    triggers = _clean_trigger_device_ids(merged.get("arrival_trigger_device_ids"))
    mappings = _clean_person_user_mappings(merged.get("person_user_mappings"))
    opt_ins = _clean_allow_spoken_briefing(merged.get("allow_spoken_briefing_on_arrival"))

    now_iso = _utc_now_iso()
    persisted = {
        "proactive_enabled": proactive_enabled,
        "quiet_hours_start": quiet_start,
        "quiet_hours_end": quiet_end,
        "announcement_cooldown_seconds": cooldown,
        "arrival_trigger_device_ids": triggers,
        "person_user_mappings": mappings,
        "allow_spoken_briefing_on_arrival": opt_ins,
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
                (PROACTIVE_ANNOUNCEMENT_SETTINGS_KEY, payload_json, now_iso),
            )
            conn.commit()

    await run_db(_save)
    return ProactiveAnnouncementSettings(
        proactive_enabled=proactive_enabled,
        quiet_hours_start=quiet_start,
        quiet_hours_end=quiet_end,
        announcement_cooldown_seconds=cooldown,
        arrival_trigger_device_ids=tuple(triggers),
        person_user_mappings=mappings,
        allow_spoken_briefing_on_arrival=opt_ins,
        source="database",
        updated_at=now_iso,
    )


ProactivePrivacyScope = Literal["shared_room", "user_opted_in"]
ProactiveOutcome = Literal[
    "spoken",
    "suppressed_quiet_hours",
    "suppressed_cooldown",
    "suppressed_disabled",
    "suppressed_non_arrival",
]

_ARRIVAL_ACTIVE_STATES: frozenset[str] = frozenset(
    {"home", "on", "open", "detected", "present", "occupied", "arrived"}
)
_ARRIVAL_IDLE_PREVIOUS_STATES: frozenset[str] = frozenset(
    {"", "not_home", "away", "off", "closed", "clear", "absent", "unoccupied", "idle", "unknown"}
)
_SENSITIVE_BRIEFING_KEYWORDS: tuple[str, ...] = (
    "password",
    "passwd",
    "mật khẩu",
    "mat khau",
    "otp",
    "mã pin",
    "ma pin",
    "pin code",
    "token",
    "secret",
    "api key",
    "api_key",
    "private key",
    "bí mật",
    "bi mat",
)


def _device_ref_candidates(device_id: str) -> tuple[str, ...]:
    clean = str(device_id or "").strip().lower()
    if not clean:
        return ()
    if ":" in clean:
        _, _, ext = clean.partition(":")
        if ext:
            return (clean, ext)
    return (clean,)


def _matches_configured_device(device_id: str, configured: Sequence[str]) -> bool:
    candidates = set(_device_ref_candidates(device_id))
    if not candidates:
        return False
    for entry in configured:
        if candidates.intersection(_device_ref_candidates(entry)):
            return True
    return False


def _resolve_mapped_user_id(
    device_id: str,
    mappings: Mapping[str, str],
) -> str | None:
    if not _is_person_entity_ref(device_id):
        return None
    candidates = _device_ref_candidates(device_id)
    if not candidates:
        return None
    normalized: dict[str, str] = {}
    for raw_key, uid in mappings.items():
        if not _is_person_entity_ref(raw_key):
            continue
        for cand in _device_ref_candidates(raw_key):
            normalized.setdefault(cand, uid)
    for cand in candidates:
        if cand in normalized:
            return normalized[cand]
    return None


def _parse_hhmm_minutes(hhmm: str) -> int:
    clean = _clean_hhmm(hhmm, "quiet_hours")
    h_str, _, m_str = clean.partition(":")
    return int(h_str) * 60 + int(m_str)


def is_within_quiet_hours(now_dt: datetime, start_hhmm: str, end_hhmm: str) -> bool:
    """Return True if now_dt's local wall-clock time falls in [start_hhmm, end_hhmm)."""
    start_min = _parse_hhmm_minutes(start_hhmm)
    end_min = _parse_hhmm_minutes(end_hhmm)
    if start_min == end_min:
        return False
    cur_min = now_dt.hour * 60 + now_dt.minute
    if start_min < end_min:
        return start_min <= cur_min < end_min
    # Overnight window crossing midnight (e.g. 22:00..07:00)
    return cur_min >= start_min or cur_min < end_min


def is_arrival_transition(
    device_id: str,
    state: str | None,
    previous_state: str | None,
    attributes: Mapping[str, Any] | None = None,
) -> bool:
    """Deterministic arrival transition detector (runs before any LLM call)."""
    attrs = attributes or {}
    cur = str(state or "").strip().lower()
    prev = str(previous_state or "").strip().lower()
    if not prev:
        prev = str(attrs.get("previous_state") or attrs.get("old_state") or "").strip().lower()

    if attrs.get("arrival") is True or str(attrs.get("event_type") or "").strip().lower() == "arrival":
        return not (prev and cur and prev == cur)

    if not cur:
        return False
    if prev and prev == cur:
        return False

    ext_id = device_id.partition(":")[2].lower() if ":" in device_id else device_id.lower()
    if ext_id.startswith("person."):
        return cur == "home" and prev != "home"

    if cur in _ARRIVAL_ACTIVE_STATES:
        return prev in _ARRIVAL_IDLE_PREVIOUS_STATES
    return False


def _is_safe_briefing_task_title(title: str) -> bool:
    from app.security.secret_guard import contains_secret_or_connection_string

    clean = " ".join(str(title or "").split()).strip()
    if not clean:
        return False
    if contains_secret_or_connection_string(clean):
        return False
    low = clean.lower()
    return not any(kw in low for kw in _SENSITIVE_BRIEFING_KEYWORDS)


class ProactiveAnnouncementEngine:
    """Deterministic arrival announcement evaluator wired to Bridge alert listeners."""

    def __init__(
        self,
        *,
        db_path: Path,
        hub: Any,
        bridge_store: Any,
        receipt_ledger: Any,
        user_store: Any | None = None,
        weather_summary_provider: Any | None = None,
        clock: Any | None = None,
    ) -> None:
        self.db_path = db_path
        self.hub = hub
        self.bridge_store = bridge_store
        self.receipt_ledger = receipt_ledger
        self.user_store = user_store
        self.weather_summary_provider = weather_summary_provider
        self._clock = clock
        self._last_spoken_by_station: dict[str, float] = {}

    def now_datetime(self) -> datetime:
        if callable(self._clock):
            val = self._clock()
            if isinstance(val, datetime):
                return val
            return datetime.fromtimestamp(float(val), tz=timezone.utc)
        return datetime.now().astimezone()

    def _resolve_station_id(self, station_id: str | None, room_area: str) -> str:
        if station_id and station_id.strip():
            return str(self.hub.resolve_target_station_id(station_id))
        clean_area = str(room_area or "").strip()
        if clean_area:
            target_cf = clean_area.casefold()
            for st in self.hub.list_stations():
                if st.get("online") and str(st.get("room_area") or "").strip().casefold() == target_cf:
                    return str(st["station_id"])
        return str(self.hub.resolve_target_station_id(None))

    async def _build_shared_context_phrases(self, language: str) -> list[str]:
        from app.voice_station.shared_room import SHARED_ROOM_PRINCIPAL

        phrases: list[str] = []
        if callable(self.weather_summary_provider):
            weather_text = str(self.weather_summary_provider() or "").strip()
            if weather_text:
                if language == "en":
                    phrases.append(f"Outside weather is {weather_text}.")
                else:
                    phrases.append(f"Thời tiết bên ngoài {weather_text}.")

        if self.bridge_store is not None:
            try:
                shared_devices = await self.bridge_store.list_connected_devices_for_user(
                    SHARED_ROOM_PRINCIPAL
                )
            except Exception:  # noqa: BLE001
                shared_devices = []
            sensor_bits: list[str] = []
            for dev in shared_devices:
                if getattr(dev, "control_type", "") != "sensor":
                    continue
                attrs = getattr(dev, "attributes", {}) or {}
                dev_class = str(attrs.get("device_class") or "").lower()
                if dev_class not in {"temperature", "humidity"}:
                    continue
                unit = str(attrs.get("unit") or "").strip()
                state_val = str(getattr(dev, "state", "") or "").strip()
                if not state_val or state_val.lower() in {"unknown", "unavailable"}:
                    continue
                label = str(getattr(dev, "name", "") or "").strip() or dev_class
                sensor_bits.append(f"{label} {state_val}{unit}")
                if len(sensor_bits) >= 2:
                    break
            if sensor_bits:
                joined = ", ".join(sensor_bits)
                if language == "en":
                    phrases.append(f"Indoor sensors: {joined}.")
                else:
                    phrases.append(f"Trong nhà hiện tại: {joined}.")
        return phrases

    async def _build_user_briefing_phrase(
        self,
        user_id: str,
        language: str,
    ) -> str:
        from app.tools.tasks_time import list_tasks_for_user

        try:
            tasks = await list_tasks_for_user(self.db_path, user_id)
        except Exception:  # noqa: BLE001
            return ""
        safe_titles: list[str] = []
        for task in tasks:
            if str(task.get("status") or "").lower() != "pending":
                continue
            title = " ".join(str(task.get("title") or "").split()).strip()
            if not _is_safe_briefing_task_title(title):
                continue
            safe_titles.append(title[:80])
            if len(safe_titles) >= 3:
                break
        if not safe_titles:
            return ""
        summary = ", ".join(safe_titles)
        if language == "en":
            return f"You have {len(safe_titles)} pending items: {summary}."
        return f"Bạn có {len(safe_titles)} việc cần chú ý: {summary}."

    async def _resolve_user_display_name(self, user_id: str) -> str:
        if self.user_store is not None:
            try:
                user_rec = await self.user_store.get_user(user_id)
                if user_rec is not None:
                    name = str(getattr(user_rec, "display_name", "") or "").strip()
                    if name:
                        return name
            except Exception:  # noqa: BLE001
                pass
        return user_id

    async def _compose_announcement_text(
        self,
        *,
        now_dt: datetime,
        privacy_scope: ProactivePrivacyScope,
        target_user_id: str | None,
    ) -> str:
        from app.security.secret_guard import redact_inline_secrets
        from app.voice_station.store import get_voice_station_settings

        vs = await get_voice_station_settings(self.db_path)
        language = "en" if vs.language == "en" else "vi"
        hour = now_dt.hour
        if language == "en":
            salutation = (
                "Good morning"
                if 5 <= hour < 12
                else ("Good afternoon" if 12 <= hour < 18 else "Good evening")
            )
            if privacy_scope == "user_opted_in" and target_user_id:
                display = await self._resolve_user_display_name(target_user_id)
                greeting = f"{salutation}, welcome home {display}."
            else:
                greeting = f"{salutation}, welcome home."
        else:
            salutation = (
                "Chào buổi sáng"
                if 5 <= hour < 12
                else ("Chào buổi chiều" if 12 <= hour < 18 else "Chào buổi tối")
            )
            if privacy_scope == "user_opted_in" and target_user_id:
                display = await self._resolve_user_display_name(target_user_id)
                greeting = f"{salutation}, chào mừng {display} về nhà."
            else:
                greeting = f"{salutation}, chào mừng về nhà."

        parts = [greeting]
        parts.extend(await self._build_shared_context_phrases(language))
        if privacy_scope == "user_opted_in" and target_user_id:
            briefing = await self._build_user_briefing_phrase(target_user_id, language)
            if briefing:
                parts.append(briefing)
        return redact_inline_secrets(" ".join(parts).strip())

    async def evaluate_arrival(
        self,
        *,
        device_id: str,
        state: str | None,
        previous_state: str | None = None,
        area: str = "",
        attributes: Mapping[str, Any] | None = None,
        station_id: str | None = None,
        explicit_user_id: str | None = None,
        bypass_rules: bool = False,
        ttl_seconds: float = 90.0,
        is_test: bool = False,
    ) -> dict[str, Any] | None:
        from app.voice_station.shared_room import SHARED_ROOM_USER_ID

        cfg = await get_proactive_announcement_settings(self.db_path)
        clean_device_id = str(device_id or "").strip()

        if not bypass_rules and not _matches_configured_device(
            clean_device_id, cfg.arrival_trigger_device_ids
        ):
            return None

        mapped_uid = (
            validate_user_id(explicit_user_id.strip())
            if explicit_user_id and explicit_user_id.strip()
            else _resolve_mapped_user_id(clean_device_id, cfg.person_user_mappings)
        )
        opted_in = bool(
            mapped_uid and cfg.allow_spoken_briefing_on_arrival.get(mapped_uid, False) is True
        )
        privacy_scope: ProactivePrivacyScope = "user_opted_in" if opted_in else "shared_room"
        effective_user_id = mapped_uid if opted_in else None

        target_station = self._resolve_station_id(station_id, area)
        now_dt = self.now_datetime()
        now_epoch = now_dt.timestamp()

        outcome: ProactiveOutcome = "spoken"
        if not bypass_rules:
            if not cfg.proactive_enabled:
                outcome = "suppressed_disabled"
            elif not is_arrival_transition(clean_device_id, state, previous_state, attributes):
                outcome = "suppressed_non_arrival"
            elif is_within_quiet_hours(now_dt, cfg.quiet_hours_start, cfg.quiet_hours_end):
                outcome = "suppressed_quiet_hours"
            else:
                last_ts = self._last_spoken_by_station.get(target_station)
                if (
                    cfg.announcement_cooldown_seconds > 0
                    and last_ts is not None
                    and (now_epoch - last_ts) < float(cfg.announcement_cooldown_seconds)
                ):
                    outcome = "suppressed_cooldown"

        spoken_text = ""
        queued_item: dict[str, Any] | None = None
        if outcome == "spoken":
            spoken_text = await self._compose_announcement_text(
                now_dt=now_dt,
                privacy_scope=privacy_scope,
                target_user_id=effective_user_id,
            )
            queued_item = self.hub.enqueue_playback(
                target_station,
                spoken_text,
                kind="proactive_announcement",
                ttl_seconds=ttl_seconds,
                privacy_scope=privacy_scope,
                metadata={
                    "trigger_device_id": clean_device_id,
                    "target_user_id": effective_user_id,
                    "is_test": is_test,
                },
            )
            if not is_test:
                self._last_spoken_by_station[target_station] = now_epoch

        receipt_meta: dict[str, Any] = {
            "trigger_device_id": clean_device_id,
            "privacy_scope": privacy_scope,
            "outcome": outcome,
            "station_id": target_station,
            "target_user_id": effective_user_id,
            "is_test": is_test,
        }
        if queued_item is not None:
            receipt_meta["item_id"] = queued_item["item_id"]

        receipt = await self.receipt_ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=effective_user_id or SHARED_ROOM_USER_ID,
            session_id=f"proactive:{target_station}",
            tool_name="proactive_announcement",
            risk_tier="low",
            outcome=outcome,
            args_obj={
                "device_id": clean_device_id,
                "state": state,
                "previous_state": previous_state,
                "area": area,
                "is_test": is_test,
            },
            result_obj={
                "outcome": outcome,
                "privacy_scope": privacy_scope,
                "station_id": target_station,
                "item_id": queued_item["item_id"] if queued_item else None,
            },
            device_id=clean_device_id,
            metadata=receipt_meta,
        )
        return {
            "status": "queued" if outcome == "spoken" else "suppressed",
            "outcome": outcome,
            "privacy_scope": privacy_scope,
            "station_id": target_station,
            "target_user_id": effective_user_id,
            "text": spoken_text,
            "item": queued_item,
            "receipt_seq": int(receipt["sequence"]),
        }

    async def handle_bridge_alert(
        self,
        alert_frame: dict[str, Any],
        recipients: set[str],
    ) -> dict[str, Any] | None:
        _ = recipients
        device_id = str(alert_frame.get("device_id") or "").strip()
        if not device_id:
            return None
        attrs = alert_frame.get("attributes")
        attrs_map = attrs if isinstance(attrs, dict) else {}
        return await self.evaluate_arrival(
            device_id=device_id,
            state=alert_frame.get("state"),
            previous_state=alert_frame.get("previous_state"),
            area=str(alert_frame.get("area") or ""),
            attributes=attrs_map,
            bypass_rules=False,
            is_test=False,
        )

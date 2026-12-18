from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx


def parse_utc_iso_epoch(raw: str) -> float | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


@dataclass(frozen=True, slots=True)
class StationConfig:
    enabled: bool = True
    wake_name: str = "Aegis"
    wake_aliases: tuple[str, ...] = field(default_factory=tuple)
    language: str = "vi"
    stt_model: str = "sherpa-vi"
    tts_engine: str = "piper"
    tts_voice: str = "vi_VN-vais1000-medium"
    input_device: str = ""
    output_device: str = ""
    vad_threshold: float = 0.5
    barge_in_enabled: bool = True
    updated_at: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StationConfig:
        raw_aliases = data.get("wake_aliases") or []
        aliases = tuple(
            str(a).strip() for a in raw_aliases if isinstance(a, str) and a.strip()
        )
        return cls(
            enabled=bool(data.get("enabled", True)),
            wake_name=str(data.get("wake_name") or "Aegis").strip() or "Aegis",
            wake_aliases=aliases,
            language=str(data.get("language") or "vi").strip().lower(),
            stt_model=str(data.get("stt_model") or "sherpa-vi").strip().lower(),
            tts_engine=str(data.get("tts_engine") or "piper").strip().lower(),
            tts_voice=str(data.get("tts_voice") or "").strip(),
            input_device=str(data.get("input_device") or "").strip(),
            output_device=str(data.get("output_device") or "").strip(),
            vad_threshold=float(data.get("vad_threshold", 0.5)),
            barge_in_enabled=bool(data.get("barge_in_enabled", True)),
            updated_at=str(data.get("updated_at") or ""),
        )


@dataclass(frozen=True, slots=True)
class PlaybackItem:
    item_id: str
    station_id: str
    text: str
    kind: str
    priority: int
    privacy_scope: str
    created_at: str
    expires_at: str
    ttl_seconds: float
    expires_epoch: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlaybackItem:
        expires_at = str(data.get("expires_at") or "")
        return cls(
            item_id=str(data.get("item_id") or ""),
            station_id=str(data.get("station_id") or ""),
            text=str(data.get("text") or ""),
            kind=str(data.get("kind") or "proactive_announcement"),
            priority=int(data.get("priority") or 0),
            privacy_scope=str(data.get("privacy_scope") or "shared_room"),
            created_at=str(data.get("created_at") or ""),
            expires_at=expires_at,
            ttl_seconds=float(data.get("ttl_seconds") or 90.0),
            expires_epoch=parse_utc_iso_epoch(expires_at),
        )


@dataclass(frozen=True, slots=True)
class TurnResponse:
    status: str
    reply: str
    session_id: str = ""
    scope: str = "shared_room"
    approval_request: dict[str, Any] | None = None


class VoiceStationCoreClient:
    """Authenticated HTTP client between a local Voice Station and Assistant Core."""

    def __init__(
        self,
        *,
        base_url: str,
        token: str = "",
        timeout_seconds: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        headers: dict[str, str] = {}
        if self.token:
            headers["X-Voice-Station-Token"] = self.token
            headers["Authorization"] = f"Bearer {self.token}"
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=timeout_seconds,
            transport=transport,
        )
        self.last_pending_mic_test: dict[str, Any] | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch_config(self, station_id: str) -> StationConfig:
        resp = await self._http.get(
            "/api/v1/voice-station/config",
            params={"station_id": station_id},
        )
        resp.raise_for_status()
        return StationConfig.from_dict(resp.json())

    async def send_heartbeat(self, payload: dict[str, Any]) -> dict[str, Any]:
        resp = await self._http.post("/api/v1/voice-station/heartbeat", json=payload)
        resp.raise_for_status()
        return dict(resp.json())

    async def submit_turn(
        self,
        *,
        station_id: str,
        room_area: str,
        transcript: str,
        session_id: str | None = None,
    ) -> TurnResponse:
        resp = await self._http.post(
            "/api/v1/voice-station/turn",
            json={
                "station_id": station_id,
                "room_area": room_area,
                "transcript": transcript,
                "session_id": session_id,
            },
        )
        resp.raise_for_status()
        body = resp.json()
        return TurnResponse(
            status=str(body.get("status") or "completed"),
            reply=str(body.get("reply") or ""),
            session_id=str(body.get("session_id") or ""),
            scope=str(body.get("scope") or "shared_room"),
            approval_request=body.get("approval_request"),
        )

    async def poll_playback(
        self,
        station_id: str,
        *,
        limit: int = 10,
    ) -> list[PlaybackItem]:
        resp = await self._http.get(
            f"/api/v1/voice-station/stations/{station_id}/playback",
            params={"limit": limit},
        )
        resp.raise_for_status()
        body = resp.json()
        pending_mic = body.get("pending_mic_test")
        self.last_pending_mic_test = dict(pending_mic) if isinstance(pending_mic, dict) else None
        return [
            PlaybackItem.from_dict(item)
            for item in (body.get("items") or [])
            if isinstance(item, dict)
        ]

    async def report_mic_test(
        self,
        station_id: str,
        test_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any] | None:
        resp = await self._http.post(
            f"/api/v1/voice-station/stations/{station_id}/mic-tests/{test_id}",
            json=payload,
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return dict(resp.json())

    async def ack_playback(
        self,
        station_id: str,
        item_id: str,
        *,
        status: str = "played",
    ) -> dict[str, Any] | None:
        resp = await self._http.post(
            f"/api/v1/voice-station/stations/{station_id}/playback/{item_id}/ack",
            json={"status": status},
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return dict(resp.json())

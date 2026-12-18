from __future__ import annotations

import asyncio
import logging
import math
import struct
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from voice_station.client import PlaybackItem, StationConfig, VoiceStationCoreClient
from voice_station.local_adapter import format_stt_engine_label
from voice_station.port import AudioDeviceInfo, AudioFrame, AudioSpeechPort
from voice_station.wake import (
    WakeMatch,
    is_conversation_end_phrase,
    is_probable_self_echo,
    match_wake_name,
)

logger = logging.getLogger("voice_station.worker")

_MAX_LIVE_PREVIEW_CHARS = 240


def _truncate_preview(raw: str) -> str:
    return " ".join(str(raw or "").split()).strip()[:_MAX_LIVE_PREVIEW_CHARS]


def _epoch_to_utc_iso(epoch_seconds: float) -> str:
    return (
        datetime.fromtimestamp(epoch_seconds, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


@dataclass(frozen=True, slots=True)
class WorkerOptions:
    station_id: str = "living_room"
    room_area: str = "Phòng khách"
    heartbeat_interval_seconds: float = 15.0
    playback_poll_interval_seconds: float = 1.0
    frame_timeout_seconds: float = 0.05
    pre_roll_frames: int = 10  # ~320ms @ 32ms/frame
    min_speech_frames: int = 6  # ~192ms active speech floor for short wake calls
    end_of_speech_silence_frames: int = 25  # ~800ms (~0.8s) natural pause tolerance
    max_utterance_frames: int = 250
    follow_up_timeout_frames: int = 250  # ~8.0s @ 32ms/frame after wake chime
    continuation_timeout_frames: int = 200  # ~6.4s @ 32ms/frame after spoken reply (0 disables)
    session_idle_ttl_seconds: float = 120.0
    echo_cooldown_frames: int = 3
    barge_in_vad_floor: float = 0.5
    idle_sleep_seconds: float = 0.02


@dataclass(slots=True)
class _ActivePlayback:
    task: asyncio.Task[bool]
    cancel_event: asyncio.Event
    text: str
    item: PlaybackItem | None
    is_conversation_reply: bool


class VoiceStationWorker:
    """Cross-platform local Voice Station state machine."""

    def __init__(
        self,
        *,
        port: AudioSpeechPort,
        client: VoiceStationCoreClient,
        options: WorkerOptions | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.port = port
        self.client = client
        self.options = options or WorkerOptions()
        self._clock: Callable[[], float] = clock if callable(clock) else time.time

        self.config: StationConfig = StationConfig()
        self.mic_available: bool = False
        self.speaker_available: bool = False
        self.input_devices: list[AudioDeviceInfo] = []
        self.output_devices: list[AudioDeviceInfo] = []
        self.listening_state: str = "idle"
        self.active_conversation: bool = False
        self.last_error: str = ""
        self.last_heard_text: str = ""
        self.last_wake_matched: bool | None = None
        self.last_reply_preview: str = ""
        self.last_heard_at: str = ""

        self._opened_input_device: str | None = None
        self._opened_output_device: str | None = None
        self._cached_sherpa_ready: bool | None = None
        self._last_heartbeat_epoch: float = 0.0
        self._last_reported_snapshot: tuple[Any, ...] | None = None
        self._last_poll_epoch: float = 0.0
        self._stop_event = asyncio.Event()

        # Utterance framing state
        self._pre_roll_frames: deque[bytes] = deque(maxlen=max(0, self.options.pre_roll_frames))
        self._speech_buffer: bytearray = bytearray()
        self._speech_sample_rate: int = 16000
        self._speech_frame_count: int = 0
        self._speech_span_frames: int = 0
        self._buffered_frame_count: int = 0
        self._trailing_silence_frames: int = 0
        self._follow_up_mode: Literal["", "wake", "continuation"] = ""
        self._follow_up_idle_frames: int = 0
        self._echo_cooldown_remaining: int = 0
        self._last_spoken_reply_text: str = ""

        # Multi-turn Session continuity
        self._active_session_id: str | None = None
        self._last_turn_epoch: float = 0.0

        # Active playback & queued proactive announcements
        self._active_playback: _ActivePlayback | None = None
        self._pending_announcements: list[PlaybackItem] = []
        self._pending_announcement_ids: set[str] = set()
        self._pending_mic_test: dict[str, Any] | None = None
        self._handled_mic_test_ids: set[str] = set()

    def now(self) -> float:
        return float(self._clock())

    def request_stop(self) -> None:
        self._stop_event.set()
        if self._active_playback is not None:
            self._active_playback.cancel_event.set()
        try:
            self.port.stop_playback()
        except Exception:  # noqa: BLE001
            pass

    async def aclose(self) -> None:
        self.request_stop()
        if self._active_playback is not None:
            active_item = self._active_playback.item
            task = self._active_playback.task
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            self._active_playback = None
            if active_item is not None:
                self._pending_announcement_ids.discard(active_item.item_id)
        try:
            self.port.close()
        except Exception:  # noqa: BLE001
            pass
        await self.client.aclose()

    def _compute_idle_state(self) -> str:
        if not self.mic_available or not self.speaker_available:
            return "degraded"
        if not self.config.enabled:
            return "muted"
        return "idle"

    def _reset_speech_buffer(self, *, clear_pre_roll: bool = False) -> None:
        self._speech_buffer.clear()
        self._speech_frame_count = 0
        self._speech_span_frames = 0
        self._buffered_frame_count = 0
        self._trailing_silence_frames = 0
        if clear_pre_roll:
            self._pre_roll_frames.clear()

    def _probe_and_open_hardware(self, *, force_reopen: bool = False) -> None:
        errors: list[str] = []
        try:
            self.input_devices = self.port.list_input_devices()
        except Exception as exc:  # noqa: BLE001
            self.input_devices = []
            errors.append(f"Input device scan failed: {exc}")

        try:
            self.output_devices = self.port.list_output_devices()
        except Exception as exc:  # noqa: BLE001
            self.output_devices = []
            errors.append(f"Output device scan failed: {exc}")

        want_in = self.config.input_device
        if force_reopen or not self.mic_available or self._opened_input_device != want_in:
            try:
                self.port.open_input(want_in)
                self.mic_available = True
                self._opened_input_device = want_in
            except Exception as exc:  # noqa: BLE001
                self.mic_available = False
                self._opened_input_device = None
                errors.append(f"Mic unavailable: {exc}")

        want_out = self.config.output_device
        if force_reopen or not self.speaker_available or self._opened_output_device != want_out:
            try:
                self.port.open_output(want_out)
                self.speaker_available = True
                self._opened_output_device = want_out
            except Exception as exc:  # noqa: BLE001
                self.speaker_available = False
                self._opened_output_device = None
                errors.append(f"Speaker unavailable: {exc}")

        self.last_error = "; ".join(errors)[:300]
        if not self.active_conversation and self._active_playback is None:
            self.listening_state = self._compute_idle_state()

    @property
    def _awaiting_follow_up(self) -> bool:
        return bool(self._follow_up_mode)

    def _clear_follow_up_state(self) -> None:
        self._follow_up_mode = ""
        self._follow_up_idle_frames = 0
        self._last_spoken_reply_text = ""

    def _abort_follow_up_if_unavailable(self) -> None:
        if self._active_playback is not None:
            return
        self._reset_speech_buffer(clear_pre_roll=True)
        if self._awaiting_follow_up:
            self._clear_follow_up_state()
            self.active_conversation = False
        if not self.active_conversation:
            self.listening_state = self._compute_idle_state()

    async def refresh_config(self, *, _push_heartbeat: bool = True) -> StationConfig:
        prev = self.config
        try:
            cfg = await self.client.fetch_config(self.options.station_id)
            self.config = cfg
            if cfg.stt_model != prev.stt_model:
                self._cached_sherpa_ready = None
                if hasattr(self.port, "active_stt_engine"):
                    self.port.active_stt_engine = ""
            devices_changed = (
                cfg.input_device != prev.input_device
                or cfg.output_device != prev.output_device
            )
            if devices_changed:
                self._probe_and_open_hardware(force_reopen=True)
            if not self.mic_available or not self.config.enabled:
                self._abort_follow_up_if_unavailable()
            elif not self.active_conversation and self._active_playback is None:
                self.listening_state = self._compute_idle_state()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to refresh Voice Station config: %s", exc)
            if not self.last_error:
                self.last_error = f"Config fetch failed: {exc}"[:300]
        if _push_heartbeat and self._last_reported_snapshot is not None:
            await self._push_heartbeat_if_changed(_allow_config_refresh=False)
        return self.config

    def _is_sherpa_vi_ready(self) -> bool:
        probe_fn = getattr(self.port, "probe_capabilities", None)
        if not callable(probe_fn):
            return True
        if self._cached_sherpa_ready is None:
            try:
                caps = probe_fn()
            except Exception:  # noqa: BLE001
                return True
            deps = caps.get("dependencies") if isinstance(caps, dict) else {}
            self._cached_sherpa_ready = bool(
                isinstance(caps, dict)
                and caps.get("sherpa_vi_model_ready")
                and isinstance(deps, dict)
                and deps.get("sherpa_onnx")
            )
        return self._cached_sherpa_ready

    def _resolve_active_stt_engine(self) -> str:
        active = str(getattr(self.port, "active_stt_engine", "") or "").strip()
        if active:
            return active
        if self.config.stt_model == "sherpa-vi" and not self._is_sherpa_vi_ready():
            return format_stt_engine_label("base", is_fallback=True)
        return format_stt_engine_label(self.config.stt_model)

    def _live_snapshot(self) -> tuple[Any, ...]:
        return (
            self.listening_state,
            self.active_conversation,
            self.mic_available,
            self.speaker_available,
            self._resolve_active_stt_engine(),
            self.last_error,
            self.last_heard_text,
            self.last_wake_matched,
            self.last_reply_preview,
            self.last_heard_at,
        )

    def _build_heartbeat_payload(self) -> dict[str, Any]:
        stt_label = self._resolve_active_stt_engine()
        tts_label = self.config.tts_engine
        if self.config.tts_voice:
            tts_label = f"{self.config.tts_engine}:{self.config.tts_voice}"
        return {
            "station_id": self.options.station_id,
            "room_area": self.options.room_area,
            "listening_state": self.listening_state,
            "mic_available": self.mic_available,
            "speaker_available": self.speaker_available,
            "active_wake_name": self.config.wake_name,
            "active_stt_engine": stt_label[:80],
            "active_tts_engine": tts_label[:80],
            "input_devices": [d.to_dict() for d in self.input_devices],
            "output_devices": [d.to_dict() for d in self.output_devices],
            "active_conversation": self.active_conversation,
            "last_error": self.last_error[:300],
            "last_heard_text": self.last_heard_text,
            "last_wake_matched": self.last_wake_matched,
            "last_reply_preview": self.last_reply_preview,
            "last_heard_at": self.last_heard_at,
        }

    async def send_heartbeat_and_sync(
        self,
        *,
        _allow_config_refresh: bool = True,
    ) -> dict[str, Any] | None:
        self._last_heartbeat_epoch = self.now()
        snapshot = self._live_snapshot()
        try:
            resp = await self.client.send_heartbeat(self._build_heartbeat_payload())
        except Exception as exc:  # noqa: BLE001
            logger.warning("Voice Station heartbeat failed: %s", exc)
            return None

        self._last_reported_snapshot = snapshot
        if _allow_config_refresh:
            remote_updated = str(resp.get("config_updated_at") or "")
            if remote_updated and remote_updated != self.config.updated_at:
                await self.refresh_config(_push_heartbeat=False)
                await self._push_heartbeat_if_changed(_allow_config_refresh=False)
        return resp

    async def _push_heartbeat_if_changed(self, *, _allow_config_refresh: bool = True) -> None:
        if self._live_snapshot() != self._last_reported_snapshot:
            await self.send_heartbeat_and_sync(_allow_config_refresh=_allow_config_refresh)

    async def _play_cue_safe(self, cue_name: str) -> None:
        if not self.speaker_available:
            return
        try:
            await self.port.play_cue(cue_name, output_device=self.config.output_device)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to play %s cue: %s", cue_name, exc)

    def _record_heard(
        self,
        transcript: str,
        *,
        matched: bool,
        prev_state: str,
        next_state: str,
    ) -> None:
        self.last_heard_text = _truncate_preview(transcript)
        self.last_wake_matched = matched
        self.last_heard_at = _epoch_to_utc_iso(self.now())
        logger.info(
            "Voice Station heard=%r matched=%s state=%s->%s",
            self.last_heard_text,
            matched,
            prev_state,
            next_state,
        )

    async def initialize(self) -> None:
        self._cached_sherpa_ready = None
        await self.refresh_config(_push_heartbeat=False)
        self._probe_and_open_hardware(force_reopen=True)
        await self.send_heartbeat_and_sync()

    def _build_initial_prompt(self) -> str:
        terms: list[str] = []
        seen: set[str] = set()
        for raw in (self.config.wake_name, *self.config.wake_aliases):
            cleaned = " ".join(str(raw or "").split()).strip()
            if not cleaned:
                continue
            key = cleaned.casefold()
            if key not in seen:
                seen.add(key)
                terms.append(cleaned)
        return ", ".join(terms)

    def _finalize_utterance_if_valid(self) -> tuple[bytes, int] | None:
        min_speech = max(1, self.options.min_speech_frames)
        is_valid = (
            self._speech_frame_count >= min_speech
            and self._speech_span_frames > 0
            and (self._speech_frame_count / self._speech_span_frames) >= 0.35
        )
        if not is_valid:
            self._reset_speech_buffer()
            return None
        pcm = bytes(self._speech_buffer)
        sr = self._speech_sample_rate
        self._reset_speech_buffer()
        return pcm, sr

    def _consume_vad_frame(
        self,
        frame: AudioFrame,
        threshold: float,
        *,
        prob: float | None = None,
    ) -> tuple[bytes, int] | None:
        """Feed one mic frame into the VAD segmenter. Returns (pcm16, sr) on end-of-speech."""
        speech_prob = float(self.port.speech_probability(frame)) if prob is None else float(prob)
        is_speech = speech_prob >= threshold

        if is_speech:
            if self._speech_frame_count == 0:
                self._speech_sample_rate = frame.sample_rate
                for chunk in self._pre_roll_frames:
                    self._speech_buffer.extend(chunk)
                    self._buffered_frame_count += 1
                self._pre_roll_frames.clear()
                self._speech_span_frames = 1
            else:
                self._pre_roll_frames.clear()
                self._speech_span_frames += self._trailing_silence_frames + 1
            self._speech_buffer.extend(frame.pcm16)
            self._buffered_frame_count += 1
            self._speech_frame_count += 1
            self._trailing_silence_frames = 0
            if self._buffered_frame_count >= self.options.max_utterance_frames:
                return self._finalize_utterance_if_valid()
            return None

        # Keep pre-roll fresh during silence (even while waiting to close a burst) so the
        # next utterance retains leading context right after a discarded or closed burst.
        if self.options.pre_roll_frames > 0:
            self._pre_roll_frames.append(frame.pcm16)

        if self._speech_frame_count > 0:
            self._speech_buffer.extend(frame.pcm16)
            self._buffered_frame_count += 1
            self._trailing_silence_frames += 1

            # Drop tiny (<3 frame) transient clicks after a brief silence gap so sparse clicks
            # cannot accumulate across long intervals while tolerating brief inter-syllable dips.
            blip_speech_limit = min(3, max(0, self.options.min_speech_frames - 1))
            blip_silence_limit = min(6, max(1, self.options.end_of_speech_silence_frames))
            if (
                self._speech_frame_count < blip_speech_limit
                and self._trailing_silence_frames >= blip_silence_limit
            ):
                self._reset_speech_buffer()
                return None

            if (
                self._trailing_silence_frames >= self.options.end_of_speech_silence_frames
                or self._buffered_frame_count >= self.options.max_utterance_frames
            ):
                return self._finalize_utterance_if_valid()
        return None

    async def _ack_announcement_item(
        self,
        item: PlaybackItem | None,
        ack_status: str,
    ) -> None:
        if item is None:
            return
        try:
            await self.client.ack_playback(
                self.options.station_id,
                item.item_id,
                status=ack_status,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to ack playback item %s: %s", item.item_id, exc)
        finally:
            self._pending_announcement_ids.discard(item.item_id)

    async def _finalize_playback(
        self,
        *,
        apply_echo_cooldown: bool = True,
        push_heartbeat: bool = True,
    ) -> None:
        active = self._active_playback
        if active is None:
            return
        completed = False
        playback_failed = False
        try:
            completed = bool(active.task.result())
        except (asyncio.CancelledError, Exception) as exc:  # noqa: BLE001
            if not isinstance(exc, asyncio.CancelledError):
                playback_failed = True
                self.last_error = f"TTS playback failed: {exc}"[:300]
                logger.warning("Voice Station TTS playback failed: %s", exc)
            completed = False
        finally:
            self._active_playback = None
            if apply_echo_cooldown:
                self._echo_cooldown_remaining = max(0, self.options.echo_cooldown_frames)
            else:
                self._echo_cooldown_remaining = 0

            enter_continuation = (
                active.is_conversation_reply
                and completed
                and not playback_failed
                and self.mic_available
                and self.config.enabled
                and self.options.continuation_timeout_frames > 0
            )
            if enter_continuation:
                drain_fn = getattr(self.port, "drain_input", None)
                if callable(drain_fn):
                    drain_fn()
                self._last_spoken_reply_text = active.text
                self._follow_up_mode = "continuation"
                self._follow_up_idle_frames = 0
                self.active_conversation = True
                self.listening_state = "listening"
            else:
                if active.is_conversation_reply:
                    self.active_conversation = False
                if not self._awaiting_follow_up:
                    self.listening_state = self._compute_idle_state()

        if active.item is not None:
            ack_status = "played" if completed else "cancelled"
            await self._ack_announcement_item(active.item, ack_status)
        if playback_failed and active.is_conversation_reply:
            await self._play_cue_safe("error")
        if push_heartbeat:
            await self._push_heartbeat_if_changed()

    async def _cancel_active_playback(self) -> None:
        active = self._active_playback
        if active is None:
            return
        active.cancel_event.set()
        try:
            self.port.stop_playback()
        except Exception:  # noqa: BLE001
            pass
        if not active.task.done():
            try:
                await active.task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self._finalize_playback(apply_echo_cooldown=False, push_heartbeat=False)

    async def _start_playback(
        self,
        text: str,
        *,
        item: PlaybackItem | None = None,
        is_conversation_reply: bool = True,
    ) -> None:
        clean_text = text.strip()
        if not clean_text or not self.speaker_available:
            if is_conversation_reply:
                self.active_conversation = False
            self.listening_state = self._compute_idle_state()
            if item is not None:
                if not clean_text:
                    await self._ack_announcement_item(item, "cancelled")
                else:
                    self._pending_announcement_ids.discard(item.item_id)
            await self._push_heartbeat_if_changed()
            return

        if item is not None and item.item_id:
            self._pending_announcement_ids.add(item.item_id)

        self.listening_state = "speaking"
        if is_conversation_reply:
            self.active_conversation = True
            self.last_reply_preview = _truncate_preview(clean_text)
        self._reset_speech_buffer(clear_pre_roll=True)

        cancel_event = asyncio.Event()
        try:
            audio = await self.port.synthesize(
                clean_text,
                engine=self.config.tts_engine,
                voice=self.config.tts_voice,
                language=self.config.language,
            )
            task = asyncio.create_task(
                self.port.play_audio(
                    audio,
                    cancel_event=cancel_event,
                    output_device=self.config.output_device,
                )
            )
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"TTS synthesis failed: {exc}"[:300]
            logger.warning("Voice Station TTS synthesis failed: %s", exc)
            if is_conversation_reply:
                self.active_conversation = False
            self.listening_state = self._compute_idle_state()
            await self._ack_announcement_item(item, "cancelled")
            if is_conversation_reply:
                await self._play_cue_safe("error")
            await self._push_heartbeat_if_changed()
            return

        self._active_playback = _ActivePlayback(
            task=task,
            cancel_event=cancel_event,
            text=clean_text,
            item=item,
            is_conversation_reply=is_conversation_reply,
        )
        await self._push_heartbeat_if_changed()
        # Let playback task begin executing (and finish immediately if non-blocking)
        await asyncio.sleep(0)
        if self._active_playback is not None and self._active_playback.task.done():
            await self._finalize_playback(apply_echo_cooldown=True)

    async def _execute_command_turn(self, command_text: str) -> None:
        clean_cmd = command_text.strip()
        if not clean_cmd:
            return
        self.active_conversation = True
        self.listening_state = "processing"
        await self._push_heartbeat_if_changed()
        await self._play_cue_safe("processing")
        session_id: str | None = None
        if (
            self._active_session_id
            and (self.now() - self._last_turn_epoch) <= self.options.session_idle_ttl_seconds
        ):
            session_id = self._active_session_id
        else:
            self._active_session_id = None

        try:
            turn = await self.client.submit_turn(
                station_id=self.options.station_id,
                room_area=self.options.room_area,
                transcript=clean_cmd,
                session_id=session_id,
            )
        except Exception as exc:  # noqa: BLE001
            resp = getattr(exc, "response", None)
            if getattr(resp, "status_code", None) in (403, 404):
                self._active_session_id = None
                self._last_turn_epoch = 0.0
            self.last_error = f"Turn failed: {exc}"[:300]
            logger.warning("Voice Station turn failed: %s", exc)
            self.active_conversation = False
            self.listening_state = self._compute_idle_state()
            await self._play_cue_safe("error")
            await self._push_heartbeat_if_changed()
            return

        self._active_session_id = turn.session_id or self._active_session_id
        self._last_turn_epoch = self.now()

        if turn.reply:
            self.last_reply_preview = _truncate_preview(turn.reply)

        if turn.reply and self.speaker_available:
            await self._start_playback(turn.reply, is_conversation_reply=True)
        else:
            self.active_conversation = False
            self.listening_state = self._compute_idle_state()
            await self._push_heartbeat_if_changed()

    async def _begin_wake_match(self, match: WakeMatch) -> None:
        await self._play_cue_safe("wake")

        if match.command:
            self._clear_follow_up_state()
            await self._execute_command_turn(match.command)
        else:
            drain_fn = getattr(self.port, "drain_input", None)
            if callable(drain_fn):
                drain_fn()
            self._clear_follow_up_state()
            self._follow_up_mode = "wake"
            self.active_conversation = True
            self.listening_state = "listening"
            await self._push_heartbeat_if_changed()

    async def _end_follow_up(
        self,
        reason: str,
        *,
        play_error_cue: bool,
        reset_session: bool = False,
    ) -> None:
        prev_state = self.listening_state
        self._clear_follow_up_state()
        if reset_session:
            self._active_session_id = None
            self._last_turn_epoch = 0.0
        self.active_conversation = False
        self.listening_state = self._compute_idle_state()
        logger.info(
            "Voice Station follow-up %s state=%s->%s",
            reason,
            prev_state,
            self.listening_state,
        )
        if play_error_cue:
            await self._play_cue_safe("error")
        await self._push_heartbeat_if_changed()

    async def _match_and_record_wake(self, transcript: str) -> WakeMatch | None:
        prev_state = self.listening_state
        match = match_wake_name(
            transcript,
            self.config.wake_name,
            self.config.wake_aliases,
        )
        if not match.matched:
            self._record_heard(
                transcript,
                matched=False,
                prev_state=prev_state,
                next_state=prev_state,
            )
            await self._push_heartbeat_if_changed()
            return None
        next_state = "processing" if match.command else "listening"
        self._record_heard(
            transcript,
            matched=True,
            prev_state=prev_state,
            next_state=next_state,
        )
        return match

    async def _handle_utterance(self, pcm16: bytes, sample_rate: int) -> None:
        transcript = (
            await self.port.transcribe(
                pcm16,
                sample_rate,
                language=self.config.language,
                model=self.config.stt_model,
                initial_prompt=self._build_initial_prompt(),
            )
        ).strip()
        if not transcript:
            if self._awaiting_follow_up:
                is_continuation = self._follow_up_mode == "continuation"
                await self._end_follow_up(
                    "continuation empty" if is_continuation else "empty",
                    play_error_cue=not is_continuation,
                )
            else:
                await self._push_heartbeat_if_changed()
            return

        if self._awaiting_follow_up:
            prev_state = self.listening_state
            is_continuation = self._follow_up_mode == "continuation"
            if is_continuation:
                if is_conversation_end_phrase(transcript):
                    next_state = self._compute_idle_state()
                    self._record_heard(
                        transcript,
                        matched=True,
                        prev_state=prev_state,
                        next_state=next_state,
                    )
                    await self._end_follow_up(
                        "ended by user",
                        play_error_cue=False,
                        reset_session=True,
                    )
                    return
                if is_probable_self_echo(transcript, self._last_spoken_reply_text):
                    await self._push_heartbeat_if_changed()
                    return

            wake_check = match_wake_name(
                transcript,
                self.config.wake_name,
                self.config.wake_aliases,
            )
            if wake_check.matched and not wake_check.command:
                self._record_heard(
                    transcript,
                    matched=True,
                    prev_state=prev_state,
                    next_state="listening",
                )
                await self._begin_wake_match(wake_check)
                return

            self._clear_follow_up_state()
            command = wake_check.command if (wake_check.matched and wake_check.command) else transcript
            self._record_heard(transcript, matched=True, prev_state=prev_state, next_state="processing")
            await self._execute_command_turn(command)
            return

        match = await self._match_and_record_wake(transcript)
        if match is not None:
            await self._begin_wake_match(match)

    async def _handle_playback_mic_frame(self, frame: AudioFrame) -> None:
        active = self._active_playback
        if active is None:
            return
        # Hard echo suppression when barge-in is disabled or frame is flagged as acoustic echo
        if not self.config.barge_in_enabled or frame.is_echo:
            self._reset_speech_buffer(clear_pre_roll=True)
            return

        threshold = max(self.config.vad_threshold, self.options.barge_in_vad_floor)
        utterance = self._consume_vad_frame(frame, threshold)
        if utterance is None:
            return

        pcm16, sr = utterance
        transcript = (
            await self.port.transcribe(
                pcm16,
                sr,
                language=self.config.language,
                model=self.config.stt_model,
                initial_prompt=self._build_initial_prompt(),
            )
        ).strip()
        if not transcript:
            await self._push_heartbeat_if_changed()
            return
        if is_probable_self_echo(transcript, active.text):
            await self._push_heartbeat_if_changed()
            return

        match = await self._match_and_record_wake(transcript)
        if match is None:
            return

        # Valid wake-name barge-in! Stop active playback immediately and start the new turn.
        await self._cancel_active_playback()
        await self._begin_wake_match(match)

    async def _poll_playback_queue_if_due(self) -> None:
        now = self.now()
        if (now - self._last_poll_epoch) < self.options.playback_poll_interval_seconds:
            return
        self._last_poll_epoch = now
        try:
            items = await self.client.poll_playback(self.options.station_id, limit=10)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Playback queue poll failed: %s", exc)
            return

        active_item_id = (
            self._active_playback.item.item_id
            if self._active_playback is not None and self._active_playback.item is not None
            else None
        )
        for item in items:
            if (
                item.item_id
                and item.item_id != active_item_id
                and item.item_id not in self._pending_announcement_ids
            ):
                self._pending_announcements.append(item)
                self._pending_announcement_ids.add(item.item_id)

        pending_mic = getattr(self.client, "last_pending_mic_test", None)
        if isinstance(pending_mic, dict):
            tid = str(pending_mic.get("test_id") or "").strip()
            if tid and tid not in self._handled_mic_test_ids:
                self._pending_mic_test = dict(pending_mic)

    async def _run_mic_test(self, test_req: dict[str, Any]) -> None:
        test_id = str(test_req.get("test_id") or "").strip()
        if not test_id:
            return
        self._handled_mic_test_ids.add(test_id)
        if len(self._handled_mic_test_ids) > 64:
            self._handled_mic_test_ids.clear()
            self._handled_mic_test_ids.add(test_id)

        duration = max(1.5, min(8.0, float(test_req.get("duration_seconds") or 4.0)))
        report_fn = getattr(self.client, "report_mic_test", None)
        if not callable(report_fn):
            return

        if not self.mic_available:
            await self._play_cue_safe("error")
            await report_fn(
                self.options.station_id,
                test_id,
                {
                    "status": "failed",
                    "wake_name": self.config.wake_name,
                    "stt_engine": self._resolve_active_stt_engine(),
                    "error": self.last_error or "Micro không khả dụng trên trạm Voice Station.",
                },
            )
            return

        prev_state = self.listening_state
        self.listening_state = "listening"
        self._reset_speech_buffer(clear_pre_roll=True)
        await self._push_heartbeat_if_changed()
        try:
            await report_fn(self.options.station_id, test_id, {"status": "recording"})
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to mark mic test %s recording: %s", test_id, exc)

        await self._play_cue_safe("wake")

        target_frames = max(1, int(round(duration / 0.032)))
        collected = bytearray()
        sample_rate = 16000
        peak_abs = 0
        sum_sq = 0.0
        total_samples = 0
        max_vad = 0.0
        started_wall = time.monotonic()
        frames_read = 0
        empty_reads = 0

        while frames_read < target_frames and (time.monotonic() - started_wall) < (duration + 1.0):
            frame = await self.port.read_mic_frame(self.options.frame_timeout_seconds)
            if frame is None:
                empty_reads += 1
                if empty_reads > max(20, target_frames):
                    break
                continue
            empty_reads = 0
            frames_read += 1
            sample_rate = frame.sample_rate
            collected.extend(frame.pcm16)
            n = len(frame.pcm16) // 2
            if n > 0:
                samples = struct.unpack(f"<{n}h", frame.pcm16[: n * 2])
                for s in samples:
                    a = -s if s < 0 else s
                    if a > peak_abs:
                        peak_abs = a
                    sum_sq += float(s * s)
                total_samples += n
            prob = float(self.port.speech_probability(frame))
            if prob > max_vad:
                max_vad = prob

        peak_level = min(1.0, peak_abs / 32768.0) if total_samples > 0 else 0.0
        rms_level = min(1.0, math.sqrt(sum_sq / total_samples) / 32768.0) if total_samples > 0 else 0.0

        self.listening_state = "processing"
        await self._push_heartbeat_if_changed()
        await self._play_cue_safe("processing")

        transcript = ""
        stt_ms = 0
        err_msg = ""
        if collected:
            t0 = time.perf_counter()
            try:
                transcript = (
                    await self.port.transcribe(
                        bytes(collected),
                        sample_rate,
                        language=self.config.language,
                        model=self.config.stt_model,
                        initial_prompt=self._build_initial_prompt(),
                    )
                ).strip()
            except Exception as exc:  # noqa: BLE001
                err_msg = f"Lỗi STT: {exc}"[:300]
                logger.warning("Mic test STT failed: %s", exc)
            stt_ms = int(round((time.perf_counter() - t0) * 1000))

        match = match_wake_name(transcript, self.config.wake_name, self.config.wake_aliases)
        if transcript:
            self._record_heard(
                transcript,
                matched=match.matched,
                prev_state="processing",
                next_state=prev_state,
            )

        payload: dict[str, Any] = {
            "status": "failed" if err_msg else "completed",
            "peak_level": peak_level,
            "rms_level": rms_level,
            "max_vad_prob": max(0.0, min(1.0, max_vad)),
            "transcript": _truncate_preview(transcript),
            "stt_latency_ms": stt_ms,
            "stt_engine": self._resolve_active_stt_engine(),
            "wake_name": self.config.wake_name,
            "wake_matched": match.matched if transcript else False,
            "matched_phrase": match.matched_phrase,
            "error": err_msg,
        }
        try:
            await report_fn(self.options.station_id, test_id, payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to report mic test %s result: %s", test_id, exc)
        finally:
            self._reset_speech_buffer(clear_pre_roll=True)
            self.listening_state = self._compute_idle_state()
            await self._push_heartbeat_if_changed()

    async def _dispatch_next_announcement_if_idle(self) -> None:
        if (
            self.active_conversation
            or self._awaiting_follow_up
            or self._active_playback is not None
            or self._speech_frame_count > 0
        ):
            return
        if not self.speaker_available or not self._pending_announcements:
            return

        while self._pending_announcements:
            item = self._pending_announcements.pop(0)
            if item.expires_epoch is not None and item.expires_epoch <= self.now():
                await self._ack_announcement_item(item, "dropped_expired")
                continue
            await self._start_playback(
                item.text,
                item=item,
                is_conversation_reply=False,
            )
            return

    async def step_once(self) -> None:
        now = self.now()
        if (now - self._last_heartbeat_epoch) >= self.options.heartbeat_interval_seconds:
            await self.send_heartbeat_and_sync()

        if self._active_playback is not None and self._active_playback.task.done():
            await self._finalize_playback(apply_echo_cooldown=True)

        await self._poll_playback_queue_if_due()

        # While actively speaking, handle mic echo gating / barge-in monitoring
        if self._active_playback is not None:
            if self.mic_available and self.config.enabled:
                frame = await self.port.read_mic_frame(self.options.frame_timeout_seconds)
                if frame is not None:
                    await self._handle_playback_mic_frame(frame)
            else:
                await asyncio.sleep(0)
            if self._active_playback is not None and self._active_playback.task.done():
                await self._finalize_playback(apply_echo_cooldown=True)
            return

        # Idle (not speaking): run pending Owner-triggered mic test before other background tasks
        if (
            self._pending_mic_test is not None
            and not self.active_conversation
            and not self._awaiting_follow_up
        ):
            mic_test = self._pending_mic_test
            self._pending_mic_test = None
            await self._run_mic_test(mic_test)
            return

        # Idle (not speaking): dispatch queued proactive announcements if no active turn
        await self._dispatch_next_announcement_if_idle()
        if self._active_playback is not None:
            return

        if not self.mic_available or not self.config.enabled:
            self._abort_follow_up_if_unavailable()
            await self._push_heartbeat_if_changed()
            return

        frame = await self.port.read_mic_frame(self.options.frame_timeout_seconds)
        if frame is None:
            return

        if self._echo_cooldown_remaining > 0:
            self._echo_cooldown_remaining -= 1
            self._pre_roll_frames.clear()
            return

        prob = float(self.port.speech_probability(frame))
        if self._awaiting_follow_up and self._speech_frame_count == 0:
            if prob < self.config.vad_threshold:
                if self.options.pre_roll_frames > 0:
                    self._pre_roll_frames.append(frame.pcm16)
                self._follow_up_idle_frames += 1
                is_continuation = self._follow_up_mode == "continuation"
                timeout_frames = (
                    self.options.continuation_timeout_frames
                    if is_continuation
                    else self.options.follow_up_timeout_frames
                )
                if self._follow_up_idle_frames >= timeout_frames:
                    await self._end_follow_up(
                        "continuation timed out" if is_continuation else "timed out",
                        play_error_cue=not is_continuation,
                    )
                return

        utterance = self._consume_vad_frame(frame, self.config.vad_threshold, prob=prob)
        if utterance is not None:
            pcm16, sr = utterance
            await self._handle_utterance(pcm16, sr)

    async def run_forever(self) -> None:
        await self.initialize()
        try:
            while not self._stop_event.is_set():
                await self.step_once()
                if not self.mic_available or not self.config.enabled:
                    await asyncio.sleep(self.options.idle_sleep_seconds)
        finally:
            await self.aclose()

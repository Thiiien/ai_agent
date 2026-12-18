from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from agent_framework.openai import OpenAIChatCompletionClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app
from voice_station.client import VoiceStationCoreClient
from voice_station.port import AudioDeviceInfo, AudioFrame, SynthesizedAudio
from voice_station.worker import VoiceStationWorker, WorkerOptions


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.1, 0.2, 0.3] for _ in texts]


def _make_fake_chat_client(reply_text: str = "Đã bật đèn phòng khách.") -> OpenAIChatCompletionClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-vs-test",
                    "object": "chat.completion",
                    "created": 1700000000,
                    "model": "fake-local-llm",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": reply_text,
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 12, "total_tokens": 22},
                },
            )
        return httpx.Response(404, json={"detail": "not found"})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    async_openai = AsyncOpenAI(
        api_key="test-key",
        base_url="http://fake-llm.local/v1",
        http_client=http_client,
    )
    return OpenAIChatCompletionClient(model="fake-local-llm", async_client=async_openai)


@dataclass
class FakeAudioSpeechPort:
    input_devices: list[AudioDeviceInfo] = field(default_factory=list)
    output_devices: list[AudioDeviceInfo] = field(default_factory=list)
    mic_open_error: str | None = None
    speaker_open_error: str | None = None
    mic_frames: list[AudioFrame] = field(default_factory=list)
    transcriptions: list[str] = field(default_factory=list)
    transcribe_calls: list[dict[str, Any]] = field(default_factory=list)
    cues_played: list[str] = field(default_factory=list)
    synthesized_calls: list[dict[str, Any]] = field(default_factory=list)
    played_texts: list[str] = field(default_factory=list)
    cancelled_playbacks: list[str] = field(default_factory=list)
    opened_input_device: str | None = None
    opened_output_device: str | None = None
    active_stt_engine: str = "faster-whisper:base(int8)"
    active_tts_engine: str = "piper"
    playback_gate: asyncio.Event | None = None
    stop_playback_calls: int = 0
    playback_started: asyncio.Event = field(default_factory=asyncio.Event)
    playback_finished: asyncio.Event = field(default_factory=asyncio.Event)

    def list_input_devices(self) -> list[AudioDeviceInfo]:
        return list(self.input_devices)

    def list_output_devices(self) -> list[AudioDeviceInfo]:
        return list(self.output_devices)

    def open_input(self, device_id: str = "") -> None:
        if self.mic_open_error:
            raise RuntimeError(self.mic_open_error)
        if not self.input_devices:
            raise RuntimeError("No audio input devices available")
        self.opened_input_device = device_id

    def open_output(self, device_id: str = "") -> None:
        if self.speaker_open_error:
            raise RuntimeError(self.speaker_open_error)
        if not self.output_devices:
            raise RuntimeError("No audio output devices available")
        self.opened_output_device = device_id

    def close(self) -> None:
        return None

    async def read_mic_frame(self, timeout_seconds: float = 0.05) -> AudioFrame | None:
        _ = timeout_seconds
        if self.mic_frames:
            return self.mic_frames.pop(0)
        return None

    def speech_probability(self, frame: AudioFrame) -> float:
        return frame.vad_hint if frame.vad_hint is not None else 0.0

    async def transcribe(
        self,
        pcm16: bytes,
        sample_rate: int,
        *,
        language: str = "vi",
        model: str = "base",
        initial_prompt: str = "",
    ) -> str:
        self.transcribe_calls.append(
            {
                "bytes": len(pcm16),
                "pcm16": pcm16,
                "sample_rate": sample_rate,
                "language": language,
                "model": model,
                "initial_prompt": initial_prompt,
            }
        )
        if self.transcriptions:
            return self.transcriptions.pop(0)
        return ""

    async def play_cue(self, cue_name: str, *, output_device: str = "") -> None:
        _ = output_device
        self.cues_played.append(cue_name)

    async def synthesize(
        self,
        text: str,
        *,
        engine: str = "piper",
        voice: str = "",
        language: str = "vi",
    ) -> SynthesizedAudio:
        self.synthesized_calls.append(
            {"text": text, "engine": engine, "voice": voice, "language": language}
        )
        return SynthesizedAudio(
            pcm16=text.encode("utf-8"),
            sample_rate=22050,
            engine=engine,
            text=text,
        )

    async def play_audio(
        self,
        audio: SynthesizedAudio,
        *,
        cancel_event: Any,
        output_device: str = "",
    ) -> bool:
        _ = output_device
        self.playback_finished.clear()
        self.playback_started.set()
        try:
            if self.playback_gate is not None:
                gate_task = asyncio.create_task(self.playback_gate.wait())
                cancel_task = asyncio.create_task(cancel_event.wait())
                _, pending = await asyncio.wait(
                    {gate_task, cancel_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
            if cancel_event.is_set():
                self.cancelled_playbacks.append(audio.text)
                return False
            self.played_texts.append(audio.text)
            return True
        finally:
            self.playback_finished.set()

    def stop_playback(self) -> None:
        self.stop_playback_calls += 1


@pytest.mark.asyncio
async def test_missing_audio_hardware_degrades_gracefully_and_reports_health(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_fake_chat_client(),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    port = FakeAudioSpeechPort(
        input_devices=[],
        output_devices=[],
        mic_open_error="PortAudio: no microphone detected",
        speaker_open_error="PortAudio: no speaker detected",
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(station_id="living_room", room_area="Phòng khách"),
    )

    try:
        await worker.initialize()
        await worker.step_once()

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as owner_http:
            res = await owner_http.get(
                "/api/v1/voice-station/stations",
                headers={"Authorization": "Bearer tok_owner"},
            )
            assert res.status_code == 200
            stations = res.json()["stations"]
            assert len(stations) == 1
            st = stations[0]
            assert st["station_id"] == "living_room"
            assert st["room_area"] == "Phòng khách"
            assert st["online"] is True
            assert st["listening_state"] == "degraded"
            assert st["mic_available"] is False
            assert st["speaker_available"] is False
            assert "microphone" in st["last_error"].lower() or "speaker" in st["last_error"].lower()
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_worker_reports_devices_and_hot_reloads_settings_without_restart(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_fake_chat_client(),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    port = FakeAudioSpeechPort(
        input_devices=[
            AudioDeviceInfo(id="mic-0", name="USB Conference Mic", is_default=True),
        ],
        output_devices=[
            AudioDeviceInfo(id="spk-0", name="Living Room Speaker", is_default=True),
        ],
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            room_area="Phòng khách",
            heartbeat_interval_seconds=0.0,
        ),
    )

    try:
        await worker.initialize()
        assert worker.config.wake_name == "Aegis"
        assert worker.listening_state == "idle"

        # Owner updates wake_name, aliases, mute, and TTS engine live in Owner Console
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as owner_http:
            upd = await owner_http.put(
                "/api/v1/voice-station/settings",
                headers={"Authorization": "Bearer tok_owner"},
                json={
                    "enabled": False,
                    "wake_name": "Trợ lý nhà",
                    "wake_aliases": ["tro ly nha", "jarvis"],
                    "tts_engine": "edge_tts",
                    "input_device": "mic-0",
                    "output_device": "spk-0",
                },
            )
            assert upd.status_code == 200

            # Next heartbeat notices config_updated_at change and hot-reloads config
            await worker.send_heartbeat_and_sync()
            assert worker.config.wake_name == "Trợ lý nhà"
            assert worker.config.wake_aliases == ("tro ly nha", "jarvis")
            assert worker.config.enabled is False
            assert worker.config.tts_engine == "edge_tts"
            assert worker.listening_state == "muted"
            assert port.opened_input_device == "mic-0"
            assert port.opened_output_device == "spk-0"

            # Subsequent heartbeat reflects updated state & enumerated devices
            await worker.send_heartbeat_and_sync()
            res = await owner_http.get(
                "/api/v1/voice-station/stations",
                headers={"Authorization": "Bearer tok_owner"},
            )
            st = res.json()["stations"][0]
            assert st["listening_state"] == "muted"
            assert st["active_wake_name"] == "Trợ lý nhà"
            assert st["input_devices"][0]["name"] == "USB Conference Mic"
            assert st["output_devices"][0]["name"] == "Living Room Speaker"
    finally:
        await worker.aclose()


def _speech_frames(count: int = 3, vad: float = 0.9, *, is_echo: bool = False) -> list[AudioFrame]:
    return [AudioFrame(pcm16=b"\x01\x02" * 512, sample_rate=16000, vad_hint=vad, is_echo=is_echo) for _ in range(count)]


def _silence_frames(count: int = 4, vad: float = 0.05) -> list[AudioFrame]:
    return [AudioFrame(pcm16=b"\x00\x00" * 512, sample_rate=16000, vad_hint=vad) for _ in range(count)]


def _make_tracking_chat_client(
    seen_messages: list[str],
    reply_factory: Any = None,
    seen_payloads: list[list[dict[str, Any]]] | None = None,
) -> OpenAIChatCompletionClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            import json

            payload = json.loads(request.content.decode("utf-8"))
            msgs = list(payload.get("messages") or [])
            if seen_payloads is not None:
                seen_payloads.append(msgs)
            user_text = ""
            for m in reversed(msgs):
                if m.get("role") == "user":
                    user_text = str(m.get("content") or "")
                    break
            seen_messages.append(user_text)
            reply = (
                reply_factory(user_text)
                if callable(reply_factory)
                else f"Đã nhận: {user_text}"
            )
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-vs-track",
                    "object": "chat.completion",
                    "created": 1700000001,
                    "model": "fake-local-llm",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": reply},
                            "finish_reason": "stop",
                        }
                    ],
                },
            )
        return httpx.Response(404, json={"detail": "not found"})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    async_openai = AsyncOpenAI(
        api_key="test-key",
        base_url="http://fake-llm.local/v1",
        http_client=http_client,
    )
    return OpenAIChatCompletionClient(model="fake-local-llm", async_client=async_openai)


def _attach_session_tracker(client: VoiceStationCoreClient) -> list[tuple[str | None, str]]:
    submitted_sessions: list[tuple[str | None, str]] = []
    orig_submit = client.submit_turn

    async def _tracking_submit(
        *,
        station_id: str,
        room_area: str,
        transcript: str,
        session_id: str | None = None,
    ) -> Any:
        resp = await orig_submit(
            station_id=station_id,
            room_area=room_area,
            transcript=transcript,
            session_id=session_id,
        )
        submitted_sessions.append((session_id, resp.session_id))
        return resp

    client.submit_turn = _tracking_submit  # type: ignore[method-assign]
    return submitted_sessions


@pytest.mark.asyncio
async def test_silence_never_invokes_stt_and_non_wake_speech_is_discarded(
    tmp_path: Path,
) -> None:
    seen_llm: list[str] = []
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(seen_llm),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
        mic_frames=_silence_frames(10, vad=0.1),
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
        ),
    )

    try:
        await worker.initialize()
        for _ in range(10):
            await worker.step_once()
        # Pure silence / low-VAD TV background never touches STT or Assistant Core
        assert port.transcribe_calls == []
        assert seen_llm == []
        assert port.played_texts == []

        # Casual conversation without wake name invokes local STT but discards without calling Assistant Core
        port.mic_frames.extend(_speech_frames(3, vad=0.85) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Hôm nay thời tiết đẹp quá cả nhà ơi")
        for _ in range(6):
            await worker.step_once()

        assert len(port.transcribe_calls) == 1
        assert seen_llm == []
        assert port.cues_played == []
        assert port.played_texts == []
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_custom_vietnamese_and_english_wake_names_single_utterance_and_wake_then_speak(
    tmp_path: Path,
) -> None:
    seen_llm: list[str] = []
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(
            seen_llm,
            reply_factory=lambda msg: f"Đã xử lý lệnh: {msg}",
        ),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            echo_cooldown_frames=0,
        ),
    )

    try:
        await worker.initialize()

        # 1) Default wake name "Aegis": single-utterance Vietnamese with "ơi" strips wake prefix
        port.mic_frames.extend(_speech_frames(3, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi, bật đèn phòng khách giúp tôi")
        for _ in range(6):
            await worker.step_once()

        assert len(seen_llm) == 1
        assert "bật đèn phòng khách giúp tôi" in seen_llm[0]
        assert "aegis" not in seen_llm[0].lower()
        assert port.cues_played == ["wake", "processing"]
        assert len(port.synthesized_calls) == 1
        assert port.synthesized_calls[0]["engine"] == "piper"  # offline Piper default
        assert len(port.played_texts) == 1
        assert "bật đèn phòng khách giúp tôi" in port.played_texts[0]

        # 2) Owner hot-reloads custom Vietnamese wake name, English alias, and optional edge_tts
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as owner_http:
            upd = await owner_http.put(
                "/api/v1/voice-station/settings",
                headers={"Authorization": "Bearer tok_owner"},
                json={
                    "wake_name": "Bác quản gia",
                    "wake_aliases": ["bac quan gia", "Jarvis"],
                    "tts_engine": "edge_tts",
                    "tts_voice": "vi-VN-HoaiMyNeural",
                },
            )
            assert upd.status_code == 200

        await worker.send_heartbeat_and_sync()
        assert worker.config.wake_name == "Bác quản gia"

        # 3) Diacritic-insensitive / fuzzy match on Vietnamese custom wake name (single-utterance)
        port.mic_frames.extend(_speech_frames(3, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Bac quan gia ơi mở quạt phòng khách")
        for _ in range(6):
            await worker.step_once()

        assert len(seen_llm) == 2
        assert "mở quạt phòng khách" in seen_llm[1]
        assert port.synthesized_calls[1]["engine"] == "edge_tts"
        assert port.synthesized_calls[1]["voice"] == "vi-VN-HoaiMyNeural"

        # 4) Wake-only English alias ("Jarvis") plays cue and captures follow-up utterance
        port.mic_frames.extend(
            _speech_frames(2, vad=0.9)
            + _silence_frames(2, vad=0.05)  # wake-only utterance ends
            + _silence_frames(1, vad=0.05)  # brief pause after chime
            + _speech_frames(3, vad=0.9)
            + _silence_frames(2, vad=0.05)  # follow-up command ends
        )
        port.transcriptions.extend(["Hey Jarvis!", "What time is it right now?"])
        for _ in range(12):
            await worker.step_once()

        assert len(seen_llm) == 3
        assert "What time is it right now?" in seen_llm[2]
        assert len(port.cues_played) >= 3
        assert len(port.played_texts) == 3
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_echo_suppression_gates_self_playback_when_barge_in_disabled_and_enabled(
    tmp_path: Path,
) -> None:
    seen_llm: list[str] = []
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(
            seen_llm,
            reply_factory=lambda _msg: "Xin chào, tôi là Aegis, nhiệt độ phòng khách đang là 26 độ.",
        ),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    gate = asyncio.Event()
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
        playback_gate=gate,
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            echo_cooldown_frames=2,
            continuation_timeout_frames=0,
        ),
    )

    try:
        # Disable barge-in -> strict mic gating while speaking + echo cooldown tail
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as owner_http:
            upd = await owner_http.put(
                "/api/v1/voice-station/settings",
                headers={"Authorization": "Bearer tok_owner"},
                json={"barge_in_enabled": False},
            )
            assert upd.status_code == 200

        await worker.initialize()
        assert worker.config.barge_in_enabled is False

        # Trigger first turn -> playback starts and stays active behind `gate`
        port.mic_frames.extend(_speech_frames(3, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi phòng khách bao nhiêu độ")
        for _ in range(5):
            await worker.step_once()
        assert worker.listening_state == "speaking"
        assert len(seen_llm) == 1
        assert len(port.transcribe_calls) == 1

        # While speaking with barge_in_enabled=False, speaker feedback frames MUST NOT invoke STT
        port.mic_frames.extend(_speech_frames(3, vad=0.95) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi bật đèn")
        for _ in range(5):
            await worker.step_once()
        assert len(port.transcribe_calls) == 1  # gated before STT!
        assert len(seen_llm) == 1
        assert port.cancelled_playbacks == []

        # Let playback finish -> cooldown tail (2 frames) also ignored
        gate.set()
        await port.playback_finished.wait()
        await worker.step_once()
        assert len(port.played_texts) == 1
        assert worker.listening_state == "idle"

        # Now enable barge-in and verify self-echo containing the wake name is STILL suppressed!
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as owner_http:
            await owner_http.put(
                "/api/v1/voice-station/settings",
                headers={"Authorization": "Bearer tok_owner"},
                json={"barge_in_enabled": True},
            )
        await worker.send_heartbeat_and_sync()
        assert worker.config.barge_in_enabled is True

        gate2 = asyncio.Event()
        port.playback_gate = gate2
        port.transcriptions.clear()
        # Drain the 2 echo cooldown frames first
        port.mic_frames.extend(_silence_frames(2, vad=0.05))
        for _ in range(2):
            await worker.step_once()

        # Start second turn
        port.mic_frames.extend(_speech_frames(3, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi kiểm tra nhiệt độ")
        for _ in range(5):
            await worker.step_once()
        assert worker.listening_state == "speaking"
        assert len(seen_llm) == 2

        # Mic picks up self-echo of our own reply ("Aegis, nhiệt độ phòng khách đang là 26 độ")
        port.mic_frames.extend(_speech_frames(3, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis nhiệt độ phòng khách đang là 26 độ")
        for _ in range(5):
            await worker.step_once()

        # Must NOT cancel playback or start a feedback loop turn!
        assert port.cancelled_playbacks == []
        assert len(seen_llm) == 2
        assert worker.listening_state == "speaking"

        gate2.set()
        await port.playback_finished.wait()
        await worker.step_once()
        assert len(port.played_texts) == 2
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_barge_in_cancels_active_playback_and_starts_new_command_turn(
    tmp_path: Path,
) -> None:
    seen_llm: list[str] = []
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(
            seen_llm,
            reply_factory=lambda msg: f"Trả lời dài cho yêu cầu: {msg}",
        ),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    gate = asyncio.Event()
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
        playback_gate=gate,
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            echo_cooldown_frames=0,
            continuation_timeout_frames=0,
        ),
    )

    try:
        await worker.initialize()

        # First turn starts long reply playback
        port.mic_frames.extend(_speech_frames(3, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi đọc tin tức hôm nay")
        for _ in range(5):
            await worker.step_once()
        assert worker.listening_state == "speaking"
        assert len(seen_llm) == 1

        # User interrupts mid-speech with a fresh wake-name command!
        # Let the second reply complete immediately once barge-in fires
        port.playback_gate = None
        port.mic_frames.extend(_speech_frames(3, vad=0.95) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi tắt đèn hành lang")
        for _ in range(6):
            await worker.step_once()

        assert port.stop_playback_calls >= 1
        assert len(port.cancelled_playbacks) == 1
        assert "đọc tin tức hôm nay" in port.cancelled_playbacks[0]
        assert len(seen_llm) == 2
        assert "tắt đèn hành lang" in seen_llm[1]
        assert any("tắt đèn hành lang" in txt for txt in port.played_texts)

        # Also verify barge-in during a queued Proactive Announcement cancels & acks it,
        # and fuzzy STT typo ("Egiz ơi") still matches wake_name="Aegis"
        gate_ann = asyncio.Event()
        port.playback_gate = gate_ann
        ann = app.state.voice_station_hub.enqueue_playback(
            "living_room",
            "Thông báo dài chào mừng về nhà",
            kind="proactive_announcement",
            ttl_seconds=90.0,
        )
        worker._last_poll_epoch = 0.0
        await worker.step_once()
        assert worker.listening_state == "speaking"

        port.playback_gate = None
        port.mic_frames.extend(_speech_frames(3, vad=0.95) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Egis ơi mở điều hòa")
        for _ in range(6):
            await worker.step_once()

        assert ann["text"] in port.cancelled_playbacks
        assert len(seen_llm) == 3
        assert "mở điều hòa" in seen_llm[2]
        remaining, _ = app.state.voice_station_hub.poll_playback("living_room")
        assert remaining == []
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_proactive_announcement_yields_during_active_turn_and_drops_expired_ttl(
    tmp_path: Path,
) -> None:
    now = [1_700_000_000.0]

    def _clock() -> float:
        return now[0]

    seen_llm: list[str] = []
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(
            seen_llm,
            reply_factory=lambda msg: f"Đang trả lời: {msg}",
        ),
        embed_fn=_const_embed,
        voice_station_clock=_clock,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    gate = asyncio.Event()
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
        playback_gate=gate,
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            echo_cooldown_frames=0,
            continuation_timeout_frames=2,
            playback_poll_interval_seconds=0.5,
        ),
        clock=_clock,
    )

    try:
        await worker.initialize()

        # 1) Start an active voice conversation (currently speaking reply, held by `gate`)
        port.mic_frames.extend(_speech_frames(3, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi mấy giờ rồi")
        for _ in range(5):
            await worker.step_once()
        assert worker.listening_state == "speaking"
        assert worker.active_conversation is True

        # 2) While conversation is active, enqueue two Proactive Announcements:
        #    - Short TTL (10s): will expire while conversation is still busy
        #    - Longer TTL (120s): will still be valid when conversation ends
        stale_item = app.state.voice_station_hub.enqueue_playback(
            "living_room",
            "Chào mừng về nhà (thông báo cũ sẽ hết hạn)",
            kind="proactive_announcement",
            ttl_seconds=10.0,
            priority=1,
        )
        fresh_item = app.state.voice_station_hub.enqueue_playback(
            "living_room",
            "Chào mừng bạn về nhà, phòng khách đang 25 độ.",
            kind="proactive_announcement",
            ttl_seconds=120.0,
            priority=0,
        )

        # Worker polls queue while busy -> MUST yield and NOT cut off active reply!
        now[0] += 1.0
        await worker.step_once()
        assert port.cancelled_playbacks == []
        assert port.played_texts == []

        # Advance clock past the short-TTL announcement while conversation is still active
        now[0] += 15.0
        await worker.step_once()
        assert port.played_texts == []

        # Now active conversation finishes -> enters continuation listening (still yields announcement!)
        port.playback_gate = None
        gate.set()
        await port.playback_finished.wait()
        now[0] += 1.0
        await worker.step_once()
        assert worker.listening_state == "listening"
        assert len(port.played_texts) == 1

        # Once continuation window expires quietly -> drops expired stale announcement and plays fresh announcement
        port.mic_frames.extend(_silence_frames(2, vad=0.05))
        for _ in range(4):
            await worker.step_once()
            await asyncio.sleep(0)

        assert len(port.played_texts) == 2
        assert "mấy giờ rồi" in port.played_texts[0]
        assert port.played_texts[1] == fresh_item["text"]
        assert all(stale_item["text"] not in txt for txt in port.played_texts)

        # Server queue is now empty (fresh item acked as played, stale expired/dropped)
        remaining, _ = app.state.voice_station_hub.poll_playback("living_room")
        assert remaining == []
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_local_adapter_degrades_gracefully_without_optional_deps_and_cli_check_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json

    from voice_station.__main__ import main as cli_main
    from voice_station.local_adapter import LocalAudioSpeechAdapter

    # CLI --check-config works cleanly on core .venv without optional [voice] packages
    rc = cli_main(
        [
            "--core-url",
            "http://127.0.0.1:8001",
            "--station-id",
            "living_room",
            "--room-area",
            "Phòng khách",
            "--cpu-threads",
            "3",
            "--check-config",
        ]
    )
    assert rc == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["status"] == "ok"
    assert captured["station_id"] == "living_room"
    assert captured["capabilities"]["cpu_threads"] == 3

    # Invalid URL rejected deterministically with exit code 2
    assert cli_main(["--core-url", "ftp://invalid", "--check-config"]) == 2

    # LocalAudioSpeechAdapter degrades cleanly inside VoiceStationWorker when optional deps/hardware are absent
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_fake_chat_client(),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    adapter = LocalAudioSpeechAdapter(
        cpu_threads=2,
        piper_models_dir=tmp_path / "piper",
        whisper_cache_dir=tmp_path / "whisper",
    )
    worker = VoiceStationWorker(
        port=adapter,
        client=client,
        options=WorkerOptions(station_id="living_room", room_area="Phòng khách"),
    )
    try:
        await worker.initialize()
        await worker.step_once()
        # Regardless of host sounddevice presence, initialize() + step_once() MUST NEVER crash
        assert worker.listening_state in ("idle", "degraded")
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_long_queued_announcement_plays_and_acks_exactly_once_across_polls(
    tmp_path: Path,
) -> None:
    now = [1_700_000_000.0]

    def _clock() -> float:
        return now[0]

    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_fake_chat_client(),
        embed_fn=_const_embed,
        voice_station_clock=_clock,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    ack_calls: list[tuple[str, str]] = []
    orig_ack = client.ack_playback

    async def _tracking_ack(station_id: str, item_id: str, *, status: str = "played") -> dict[str, Any]:
        ack_calls.append((item_id, status))
        return await orig_ack(station_id, item_id, status=status)

    client.ack_playback = _tracking_ack  # type: ignore[method-assign]

    gate = asyncio.Event()
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
        playback_gate=gate,
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            playback_poll_interval_seconds=1.0,
            echo_cooldown_frames=0,
        ),
        clock=_clock,
    )

    try:
        await worker.initialize()
        ann = app.state.voice_station_hub.enqueue_playback(
            "living_room",
            "Chào mừng về nhà, đây là thông báo dài hơn hai giây.",
            kind="proactive_announcement",
            ttl_seconds=90.0,
        )

        # First poll starts long announcement playback (held behind gate)
        now[0] += 1.5
        await worker.step_once()
        assert worker.listening_state == "speaking"
        assert len(port.synthesized_calls) == 1

        # Advance clock past >2 poll intervals while announcement is STILL playing
        for _ in range(3):
            now[0] += 1.5
            await worker.step_once()
        assert worker.listening_state == "speaking"
        assert len(port.synthesized_calls) == 1

        # Release playback gate -> playback completes, acks ONCE, and never replays on later polls
        gate.set()
        await port.playback_finished.wait()
        now[0] += 1.5
        await worker.step_once()
        now[0] += 1.5
        await worker.step_once()

        assert port.played_texts == [ann["text"]]
        assert len(port.synthesized_calls) == 1
        assert ack_calls == [(ann["item_id"], "played")]
        remaining, _ = app.state.voice_station_hub.poll_playback("living_room")
        assert remaining == []
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_synthesis_failure_on_queued_announcement_acks_cancelled_without_retry_loop(
    tmp_path: Path,
) -> None:
    now = [1_700_000_000.0]

    def _clock() -> float:
        return now[0]

    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_fake_chat_client(),
        embed_fn=_const_embed,
        voice_station_clock=_clock,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    ack_calls: list[tuple[str, str]] = []
    orig_ack = client.ack_playback

    async def _tracking_ack(station_id: str, item_id: str, *, status: str = "played") -> dict[str, Any]:
        ack_calls.append((item_id, status))
        return await orig_ack(station_id, item_id, status=status)

    client.ack_playback = _tracking_ack  # type: ignore[method-assign]

    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )
    synth_attempts = 0

    async def _failing_synthesize(
        text: str,
        *,
        engine: str = "piper",
        voice: str = "",
        language: str = "vi",
    ) -> SynthesizedAudio:
        nonlocal synth_attempts
        _ = (text, engine, voice, language)
        synth_attempts += 1
        raise RuntimeError("Piper ONNX model missing")

    port.synthesize = _failing_synthesize  # type: ignore[method-assign]

    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            playback_poll_interval_seconds=1.0,
        ),
        clock=_clock,
    )

    try:
        await worker.initialize()
        ann = app.state.voice_station_hub.enqueue_playback(
            "living_room",
            "Thông báo sẽ lỗi tổng hợp giọng nói.",
            kind="proactive_announcement",
            ttl_seconds=90.0,
        )

        # First poll attempts synthesis, fails, and acks as cancelled immediately
        now[0] += 1.5
        await worker.step_once()
        assert synth_attempts == 1
        assert ack_calls == [(ann["item_id"], "cancelled")]
        assert "synthesis failed" in worker.last_error.lower()

        # Subsequent polls MUST NOT re-fetch or retry synthesis
        for _ in range(3):
            now[0] += 1.5
            await worker.step_once()
        assert synth_attempts == 1
        assert ack_calls == [(ann["item_id"], "cancelled")]
        remaining, _ = app.state.voice_station_hub.poll_playback("living_room")
        assert remaining == []
    finally:
        await worker.aclose()


def test_local_adapter_piper_model_path_rejects_traversal_and_absolute_paths(
    tmp_path: Path,
) -> None:
    from voice_station.local_adapter import LocalAudioSpeechAdapter

    models_dir = tmp_path / "piper"
    models_dir.mkdir(parents=True, exist_ok=True)
    valid_model = models_dir / "vi_VN-vais1000-medium.onnx"
    valid_model.write_bytes(b"fake-onnx")
    outside_secret = tmp_path / "outside.onnx"
    outside_secret.write_bytes(b"secret")

    adapter = LocalAudioSpeechAdapter(piper_models_dir=models_dir)
    assert adapter._resolve_piper_model_path("vi_VN-vais1000-medium") == valid_model.resolve()
    assert adapter._resolve_piper_model_path("vi_VN-vais1000-medium.onnx") == valid_model.resolve()

    for bad_voice in (
        "../../etc/passwd",
        "..\\outside.onnx",
        "../outside",
        "C:\\Windows\\win.ini",
        "/etc/passwd",
        str(outside_secret),
        "sub/model.onnx",
    ):
        with pytest.raises(ValueError):
            adapter._resolve_piper_model_path(bad_voice)


def test_local_adapter_piper_supports_v19_synthesize_wav(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types
    import wave

    from voice_station.local_adapter import LocalAudioSpeechAdapter

    models_dir = tmp_path / "piper"
    models_dir.mkdir(parents=True, exist_ok=True)
    model_path = models_dir / "vi_VN-vais1000-medium.onnx"
    model_path.write_bytes(b"fake-onnx")

    class _FakePiperVoice:
        @classmethod
        def load(cls, path: str) -> "_FakePiperVoice":
            return cls()

        def synthesize(self, text: str) -> list[bytes]:
            raise AssertionError("piper-tts >= 1.3 must call synthesize_wav, not synthesize(text, wav_file)")

        def synthesize_wav(self, text: str, wav_file: wave.Wave_write) -> None:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(22050)
            wav_file.writeframes(b"\x01\x00" * 320)

    fake_pkg = types.ModuleType("piper_tts")
    fake_voice_mod = types.ModuleType("piper_tts.voice")
    fake_voice_mod.PiperVoice = _FakePiperVoice  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "piper_tts", fake_pkg)
    monkeypatch.setitem(sys.modules, "piper_tts.voice", fake_voice_mod)

    adapter = LocalAudioSpeechAdapter(piper_models_dir=models_dir)
    audio = adapter._synthesize_piper_sync("Xin chào", "vi_VN-vais1000-medium")
    assert audio.engine == "piper"
    assert audio.sample_rate == 22050
    assert len(audio.pcm16) == 640


@pytest.mark.asyncio
async def test_local_adapter_plays_three_distinct_short_acoustic_cues() -> None:
    from voice_station.local_adapter import LocalAudioSpeechAdapter

    written_streams: list[bytes] = []

    class _FakeOutputStream:
        def __init__(self, **kwargs: Any) -> None:
            _ = kwargs
            self._buf = bytearray()

        def __enter__(self) -> "_FakeOutputStream":
            return self

        def __exit__(self, *args: Any) -> None:
            written_streams.append(bytes(self._buf))

        def write(self, data: bytes) -> None:
            self._buf.extend(data)

    class _FakeSoundDevice:
        RawOutputStream = _FakeOutputStream

    adapter = LocalAudioSpeechAdapter(sample_rate=16000)
    adapter._sd = _FakeSoundDevice()

    for cue in ("wake", "processing", "error", "unknown_fallback"):
        await adapter.play_cue(cue)

    assert len(written_streams) == 4
    wake_pcm, proc_pcm, err_pcm, fallback_pcm = written_streams

    # All three cues are non-empty, short (< 0.35s @ 16kHz PCM16), and mutually distinct
    for pcm in (wake_pcm, proc_pcm, err_pcm):
        assert len(pcm) > 0
        assert len(pcm) < int(16000 * 0.35) * 2
    assert len({wake_pcm, proc_pcm, err_pcm}) == 3
    assert len(proc_pcm) < len(wake_pcm)
    assert fallback_pcm == wake_pcm


@pytest.mark.asyncio
async def test_worker_live_feedback_cues_immediate_heartbeats_and_clean_logs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    now = [1_700_000_000.0]

    def _clock() -> float:
        return now[0]

    seen_llm: list[str] = []
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(
            seen_llm,
            reply_factory=lambda msg: f"Đã hoàn tất yêu cầu: {msg}",
        ),
        embed_fn=_const_embed,
        voice_station_clock=_clock,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    heartbeats: list[dict[str, Any]] = []
    orig_send_hb = client.send_heartbeat

    async def _tracking_hb(payload: dict[str, Any]) -> dict[str, Any]:
        heartbeats.append(dict(payload))
        return await orig_send_hb(payload)

    client.send_heartbeat = _tracking_hb  # type: ignore[method-assign]

    gate = asyncio.Event()
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
        playback_gate=gate,
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            room_area="Phòng khách",
            heartbeat_interval_seconds=9999.0,  # disable periodic heartbeats to prove transition pushes
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            follow_up_timeout_frames=3,
            continuation_timeout_frames=2,
            echo_cooldown_frames=0,
        ),
        clock=_clock,
    )

    caplog.set_level(logging.INFO, logger="voice_station.worker")
    try:
        await worker.initialize()
        assert len(heartbeats) == 1
        assert heartbeats[0]["listening_state"] == "idle"

        # A) Silence steps must NOT spam duplicate heartbeats
        port.mic_frames.extend(_silence_frames(4, vad=0.05))
        for _ in range(4):
            await worker.step_once()
        assert len(heartbeats) == 1

        # B) Non-wake utterance pushes immediate heartbeat with last_heard_text + last_wake_matched=False
        now[0] += 5.0
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Hôm nay trời mát quá")
        for _ in range(4):
            await worker.step_once()

        assert port.cues_played == []
        assert len(heartbeats) == 2
        assert heartbeats[-1]["listening_state"] == "idle"
        assert heartbeats[-1]["last_heard_text"] == "Hôm nay trời mát quá"
        assert heartbeats[-1]["last_wake_matched"] is False
        assert heartbeats[-1]["last_heard_at"]

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as owner_http:
            st_res = await owner_http.get(
                "/api/v1/voice-station/stations",
                headers={"Authorization": "Bearer tok_owner"},
            )
            st = st_res.json()["stations"][0]
            assert st["last_heard_text"] == "Hôm nay trời mát quá"
            assert st["last_wake_matched"] is False
            assert st["last_heard_at"]

        assert any(
            "heard=" in rec.getMessage() and "matched=False" in rec.getMessage()
            for rec in caplog.records
        )

        # C) Wake-only utterance plays "wake" and pushes "listening"; follow-up timeout plays "error" and returns to "idle"
        now[0] += 5.0
        hb_before_wake = len(heartbeats)
        port.mic_frames.extend(
            _speech_frames(2, vad=0.9)
            + _silence_frames(2, vad=0.05)  # wake-only utterance ends
            + _silence_frames(3, vad=0.05)  # follow-up timeout triggers
        )
        port.transcriptions.append("Aegis")
        for _ in range(4):
            await worker.step_once()

        assert port.cues_played == ["wake"]
        assert worker.listening_state == "listening"
        assert heartbeats[-1]["listening_state"] == "listening"
        assert heartbeats[-1]["last_heard_text"] == "Aegis"
        assert heartbeats[-1]["last_wake_matched"] is True

        for _ in range(3):
            await worker.step_once()

        assert port.cues_played == ["wake", "error"]
        assert worker.listening_state == "idle"
        assert [h["listening_state"] for h in heartbeats[hb_before_wake:]] == ["listening", "idle"]

        # D) Single-utterance wake+command plays "wake" + "processing", pushes processing -> speaking -> idle with reply preview
        now[0] += 5.0
        hb_before_cmd = len(heartbeats)
        port.cues_played.clear()
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi bật đèn phòng khách")
        for _ in range(4):
            await worker.step_once()

        assert port.cues_played == ["wake", "processing"]
        assert worker.listening_state == "speaking"
        assert len(seen_llm) == 1
        cmd_states = [h["listening_state"] for h in heartbeats[hb_before_cmd:]]
        assert cmd_states == ["processing", "speaking"]
        assert "bật đèn phòng khách" in heartbeats[-1]["last_reply_preview"]
        assert heartbeats[-1]["last_heard_text"] == "Aegis ơi bật đèn phòng khách"
        assert heartbeats[-1]["last_wake_matched"] is True

        # Finish playback -> enters continuation listening, then returns quietly to idle (no error cue)
        gate.set()
        await port.playback_finished.wait()
        await worker.step_once()
        assert worker.listening_state == "listening"
        assert heartbeats[-1]["listening_state"] == "listening"

        port.mic_frames.extend(_silence_frames(2, vad=0.05))
        for _ in range(2):
            await worker.step_once()
        assert worker.listening_state == "idle"
        assert heartbeats[-1]["listening_state"] == "idle"
        assert port.cues_played == ["wake", "processing"]

        assert any(
            "heard=" in rec.getMessage() and "matched=True" in rec.getMessage()
            for rec in caplog.records
        )

        # E) Turn submission failure plays "error" cue and reports error + idle immediately
        async def _boom_turn(**kwargs: Any) -> Any:
            _ = kwargs
            raise RuntimeError("Core unreachable")

        client.submit_turn = _boom_turn  # type: ignore[method-assign]
        now[0] += 5.0
        hb_before_err = len(heartbeats)
        port.cues_played.clear()
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi tắt quạt")
        for _ in range(4):
            await worker.step_once()

        assert port.cues_played == ["wake", "processing", "error"]
        assert worker.listening_state == "idle"
        assert [h["listening_state"] for h in heartbeats[hb_before_err:]] == ["processing", "idle"]
        assert "Core unreachable" in heartbeats[-1]["last_error"]
    finally:
        await worker.aclose()


def test_cli_suppresses_httpx_and_httpcore_info_logs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import logging

    from voice_station.__main__ import main as cli_main

    logging.getLogger("httpx").setLevel(logging.INFO)
    logging.getLogger("httpcore").setLevel(logging.INFO)

    rc = cli_main(["--core-url", "http://127.0.0.1:8001", "--check-config"])
    _ = capsys.readouterr()
    assert rc == 0
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


@pytest.mark.asyncio
async def test_worker_aborts_follow_up_and_pushes_muted_and_degraded_heartbeats(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_fake_chat_client(),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    heartbeats: list[dict[str, Any]] = []
    orig_send_hb = client.send_heartbeat

    async def _tracking_hb(payload: dict[str, Any]) -> dict[str, Any]:
        heartbeats.append(dict(payload))
        return await orig_send_hb(payload)

    client.send_heartbeat = _tracking_hb  # type: ignore[method-assign]

    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            heartbeat_interval_seconds=9999.0,
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            follow_up_timeout_frames=5,
            echo_cooldown_frames=0,
        ),
    )

    try:
        await worker.initialize()
        assert heartbeats[-1]["listening_state"] == "idle"

        # Enter follow-up listening and accumulate 1 idle frame
        port.mic_frames.extend(
            _speech_frames(2, vad=0.9)
            + _silence_frames(2, vad=0.05)
            + _silence_frames(1, vad=0.05)
        )
        port.transcriptions.append("Aegis")
        for _ in range(5):
            await worker.step_once()
        assert worker.listening_state == "listening"
        assert worker._awaiting_follow_up is True
        assert worker._follow_up_idle_frames == 1

        # Owner mutes station mid-follow-up -> refresh_config aborts follow-up and pushes "muted"
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as owner_http:
            res = await owner_http.put(
                "/api/v1/voice-station/settings",
                headers={"Authorization": "Bearer tok_owner"},
                json={"enabled": False},
            )
            assert res.status_code == 200

        hb_before_mute = len(heartbeats)
        await worker.refresh_config()
        assert worker._awaiting_follow_up is False
        assert worker._follow_up_idle_frames == 0
        assert worker.active_conversation is False
        assert worker.listening_state == "muted"
        assert [h["listening_state"] for h in heartbeats[hb_before_mute:]] == ["muted"]

        # Re-enable station and enter follow-up again
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as owner_http:
            res = await owner_http.put(
                "/api/v1/voice-station/settings",
                headers={"Authorization": "Bearer tok_owner"},
                json={"enabled": True},
            )
            assert res.status_code == 200
        await worker.refresh_config()
        assert worker.listening_state == "idle"

        port.mic_frames.extend(
            _speech_frames(2, vad=0.9)
            + _silence_frames(2, vad=0.05)
            + _silence_frames(1, vad=0.05)
        )
        port.transcriptions.append("Aegis")
        for _ in range(5):
            await worker.step_once()
        assert worker.listening_state == "listening"
        assert worker._awaiting_follow_up is True
        assert worker._follow_up_idle_frames == 1

        # Mic drops mid-follow-up -> step_once aborts follow-up and pushes "degraded" once
        hb_before_degraded = len(heartbeats)
        worker.mic_available = False
        await worker.step_once()
        await worker.step_once()
        assert worker._awaiting_follow_up is False
        assert worker._follow_up_idle_frames == 0
        assert worker.active_conversation is False
        assert worker.listening_state == "degraded"
        assert [h["listening_state"] for h in heartbeats[hb_before_degraded:]] == ["degraded"]
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_worker_plays_error_cue_when_conversation_reply_tts_synthesis_fails(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_fake_chat_client(reply_text="Bây giờ là 9 giờ sáng."),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    heartbeats: list[dict[str, Any]] = []
    orig_send_hb = client.send_heartbeat

    async def _tracking_hb(payload: dict[str, Any]) -> dict[str, Any]:
        heartbeats.append(dict(payload))
        return await orig_send_hb(payload)

    client.send_heartbeat = _tracking_hb  # type: ignore[method-assign]

    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )

    async def _failing_synthesize(
        text: str,
        *,
        engine: str = "piper",
        voice: str = "",
        language: str = "vi",
    ) -> SynthesizedAudio:
        _ = (text, engine, voice, language)
        raise RuntimeError("Piper voice model corrupt")

    port.synthesize = _failing_synthesize  # type: ignore[method-assign]

    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            heartbeat_interval_seconds=9999.0,
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            echo_cooldown_frames=0,
        ),
    )

    try:
        await worker.initialize()
        hb_before = len(heartbeats)
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi mấy giờ rồi")
        for _ in range(4):
            await worker.step_once()

        assert port.cues_played == ["wake", "processing", "error"]
        assert worker.listening_state == "idle"
        assert worker.active_conversation is False
        assert "synthesis failed" in worker.last_error.lower()
        assert [h["listening_state"] for h in heartbeats[hb_before:]] == ["processing", "idle"]
        assert "synthesis failed" in heartbeats[-1]["last_error"].lower()
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_worker_segmentation_preroll_min_speech_extended_pause_and_initial_prompt(
    tmp_path: Path,
) -> None:
    seen_llm: list[str] = []
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(seen_llm),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )
    opts = WorkerOptions(station_id="living_room", echo_cooldown_frames=0)
    assert opts.pre_roll_frames == 10
    assert opts.min_speech_frames == 6
    assert opts.end_of_speech_silence_frames == 25
    assert opts.follow_up_timeout_frames == 250
    assert opts.continuation_timeout_frames == 200
    assert opts.session_idle_ttl_seconds == 120.0

    worker = VoiceStationWorker(port=port, client=client, options=opts)

    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as owner_http:
            upd = await owner_http.put(
                "/api/v1/voice-station/settings",
                headers={"Authorization": "Bearer tok_owner"},
                json={
                    "wake_name": "Aegis",
                    "wake_aliases": ["ê gít", "a git"],
                },
            )
            assert upd.status_code == 200

        await worker.initialize()

        # 1) Transient noise burst shorter than ~0.19s (5 speech frames < 6) is rejected without calling STT
        port.mic_frames.extend(_speech_frames(5, vad=0.9) + _silence_frames(25, vad=0.05))
        for _ in range(30):
            await worker.step_once()
        assert port.transcribe_calls == []
        assert seen_llm == []

        # 2) Pre-roll keeps ~320ms (last 10 quiet frames) + natural mid-sentence pause (10 silence frames < 25)
        #    does not split the command into two STT calls!
        tagged_quiet = [
            AudioFrame(pcm16=bytes([i]) * 1024, sample_rate=16000, vad_hint=0.05)
            for i in range(1, 16)  # 15 quiet frames -> frames 6..15 must be retained as pre-roll
        ]
        speech_part_1 = [
            AudioFrame(pcm16=b"\xaa" * 1024, sample_rate=16000, vad_hint=0.92)
            for _ in range(8)
        ]
        mid_pause = [
            AudioFrame(pcm16=b"\x00" * 1024, sample_rate=16000, vad_hint=0.05)
            for _ in range(10)  # ~320ms mid-sentence pause (< 0.8s threshold)
        ]
        speech_part_2 = [
            AudioFrame(pcm16=b"\xbb" * 1024, sample_rate=16000, vad_hint=0.92)
            for _ in range(6)  # total active speech = 14 frames (>= 12)
        ]
        end_silence = _silence_frames(25, vad=0.05)  # ~0.8s end-of-speech

        all_frames = tagged_quiet + speech_part_1 + mid_pause + speech_part_2 + end_silence
        port.mic_frames.extend(all_frames)
        port.transcriptions.append("Aegis ơi bật đèn phòng khách")
        for _ in range(len(all_frames)):
            await worker.step_once()

        assert len(port.transcribe_calls) == 1
        call = port.transcribe_calls[0]
        pcm = call["pcm16"]
        # First 10 frames of captured audio MUST be tagged_quiet[5:15] (bytes 6..15), NOT frames 1..5
        expected_preroll = b"".join(f.pcm16 for f in tagged_quiet[5:])
        assert pcm.startswith(expected_preroll)
        assert (bytes([5]) * 1024) not in pcm[: len(expected_preroll)]
        # Total frames = 10 pre-roll + 8 speech1 + 10 mid_pause + 6 speech2 + 25 end_silence = 59 frames
        assert len(pcm) == 59 * 1024
        # initial_prompt includes wake_name and wake_aliases
        prompt = call["initial_prompt"]
        assert "Aegis" in prompt
        assert "ê gít" in prompt
        assert "a git" in prompt
        assert len(seen_llm) == 1
        assert "bật đèn phòng khách" in seen_llm[0]
    finally:
        await worker.aclose()


def test_local_adapter_onnx_silero_vad_pytorch_free_v5_v6_and_rms_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types
    import numpy as np

    from voice_station.local_adapter import LocalAudioSpeechAdapter

    class _FakeInput:
        def __init__(self, name: str, shape: list[Any]) -> None:
            self.name = name
            self.shape = shape

    class _FakeSessionOptions:
        inter_op_num_threads: int = 1
        intra_op_num_threads: int = 1
        enable_cpu_mem_arena: bool = False
        log_severity_level: int = 4

    def _make_fake_ort(session_cls: type[Any]) -> types.ModuleType:
        mod = types.ModuleType("onnxruntime")
        mod.SessionOptions = _FakeSessionOptions  # type: ignore[attr-defined]
        mod.InferenceSession = session_cls  # type: ignore[attr-defined]
        return mod

    sherpa_dir = tmp_path / "sherpa"
    sherpa_dir.mkdir(parents=True, exist_ok=True)
    vad_file = sherpa_dir / "silero_vad.onnx"
    vad_file.write_bytes(b"fake-silero")
    frame = AudioFrame(pcm16=b"\x10\x00" * 512, sample_rate=16000)

    # 1) Silero v5 schema (input [batch, 576], state [2, batch, 128], sr [])
    seen_v5_calls: list[dict[str, Any]] = []

    class _FakeV5Session:
        def __init__(self, path: str, **kwargs: Any) -> None:
            _ = (path, kwargs)

        def get_inputs(self) -> list[_FakeInput]:
            return [
                _FakeInput("input", ["batch", 576]),
                _FakeInput("state", [2, "batch", 128]),
                _FakeInput("sr", []),
            ]

        def run(self, output_names: Any, feed: dict[str, Any]) -> list[Any]:
            _ = output_names
            seen_v5_calls.append(
                {
                    "keys": sorted(feed.keys()),
                    "input_shape": tuple(feed["input"].shape),
                    "state_shape": tuple(feed["state"].shape),
                    "sr": int(feed["sr"]),
                }
            )
            return [np.array([[0.82]], dtype=np.float32), np.ones((2, 1, 128), dtype=np.float32) * 0.25]

    monkeypatch.setitem(sys.modules, "onnxruntime", _make_fake_ort(_FakeV5Session))
    adapter_v5 = LocalAudioSpeechAdapter(sherpa_models_dir=sherpa_dir)
    assert abs(adapter_v5.speech_probability(frame) - 0.82) < 1e-5
    assert adapter_v5._vad_backend == "onnx_silero"
    assert adapter_v5._vad_model._schema == "v5"
    assert seen_v5_calls == [
        {
            "keys": ["input", "sr", "state"],
            "input_shape": (1, 576),
            "state_shape": (2, 1, 128),
            "sr": 16000,
        }
    ]
    assert adapter_v5.probe_capabilities()["onnx_vad_ready"] is True

    # 2) Silero v4 schema (k2-fsa/sherpa-onnx silero_vad.onnx: input [batch, 512], sr [], h/c [2, batch, 64])
    seen_v4_calls: list[dict[str, Any]] = []

    class _FakeV4Session:
        def __init__(self, path: str, **kwargs: Any) -> None:
            _ = (path, kwargs)

        def get_inputs(self) -> list[_FakeInput]:
            return [
                _FakeInput("input", ["batch", 512]),
                _FakeInput("sr", []),
                _FakeInput("h", [2, "batch", 64]),
                _FakeInput("c", [2, "batch", 64]),
            ]

        def run(self, output_names: Any, feed: dict[str, Any]) -> list[Any]:
            _ = output_names
            seen_v4_calls.append(
                {
                    "keys": sorted(feed.keys()),
                    "input_shape": tuple(feed["input"].shape),
                    "h_shape": tuple(feed["h"].shape),
                    "c_shape": tuple(feed["c"].shape),
                    "sr": int(feed["sr"]),
                }
            )
            return [
                np.array([[0.74]], dtype=np.float32),
                np.zeros((2, 1, 64), dtype=np.float32),
                np.zeros((2, 1, 64), dtype=np.float32),
            ]

    monkeypatch.setitem(sys.modules, "onnxruntime", _make_fake_ort(_FakeV4Session))
    adapter_v4 = LocalAudioSpeechAdapter(sherpa_models_dir=sherpa_dir)
    assert abs(adapter_v4.speech_probability(frame) - 0.74) < 1e-5
    assert adapter_v4._vad_backend == "onnx_silero"
    assert adapter_v4._vad_model._schema == "v4"
    assert seen_v4_calls == [
        {
            "keys": ["c", "h", "input", "sr"],
            "input_shape": (1, 512),
            "h_shape": (2, 1, 64),
            "c_shape": (2, 1, 64),
            "sr": 16000,
        }
    ]

    # 2b) Silero v4 sherpa-onnx release schema (k2-fsa/sherpa-onnx silero_vad.onnx: x [1, 512], h/c [2, 1, 64], no sr)
    seen_sherpa_vad_calls: list[dict[str, Any]] = []

    class _FakeSherpaVadSession:
        def __init__(self, path: str, **kwargs: Any) -> None:
            _ = (path, kwargs)

        def get_inputs(self) -> list[_FakeInput]:
            return [
                _FakeInput("x", [1, 512]),
                _FakeInput("h", [2, 1, 64]),
                _FakeInput("c", [2, 1, 64]),
            ]

        def run(self, outputs: Any, feed: dict[str, Any]) -> list[Any]:
            _ = outputs
            seen_sherpa_vad_calls.append(
                {
                    "keys": sorted(feed.keys()),
                    "x_shape": tuple(feed["x"].shape),
                    "h_shape": tuple(feed["h"].shape),
                    "c_shape": tuple(feed["c"].shape),
                }
            )
            return [
                np.array([[0.91]], dtype=np.float32),
                np.zeros((2, 1, 64), dtype=np.float32),
                np.zeros((2, 1, 64), dtype=np.float32),
            ]

    monkeypatch.setitem(sys.modules, "onnxruntime", _make_fake_ort(_FakeSherpaVadSession))
    adapter_sherpa_vad = LocalAudioSpeechAdapter(sherpa_models_dir=sherpa_dir)
    assert abs(adapter_sherpa_vad.speech_probability(frame) - 0.91) < 1e-5
    assert adapter_sherpa_vad._vad_backend == "onnx_silero"
    assert adapter_sherpa_vad._vad_model._schema == "v4_sherpa"
    assert seen_sherpa_vad_calls == [
        {
            "keys": ["c", "h", "x"],
            "x_shape": (1, 512),
            "h_shape": (2, 1, 64),
            "c_shape": (2, 1, 64),
        }
    ]

    # 3) Silero v6 schema (faster-whisper bundled silero_vad_v6.onnx: input [batch, 576], h/c [1, batch, 128], no sr)
    seen_v6_calls: list[dict[str, Any]] = []
    fw_assets_dir = tmp_path / "fw_assets"
    fw_assets_dir.mkdir(parents=True, exist_ok=True)
    (fw_assets_dir / "silero_vad_v6.onnx").write_bytes(b"fake-silero-v6")

    fake_fw = types.ModuleType("faster_whisper")
    fake_fw_utils = types.ModuleType("faster_whisper.utils")
    fake_fw_utils.get_assets_path = lambda: str(fw_assets_dir)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", fake_fw_utils)

    class _FakeV6Session:
        def __init__(self, path: str, **kwargs: Any) -> None:
            _ = (path, kwargs)

        def get_inputs(self) -> list[_FakeInput]:
            return [
                _FakeInput("input", ["batch", 576]),
                _FakeInput("h", [1, "batch", 128]),
                _FakeInput("c", [1, "batch", 128]),
            ]

        def run(self, output_names: Any, feed: dict[str, Any]) -> list[Any]:
            _ = output_names
            seen_v6_calls.append(
                {
                    "keys": sorted(feed.keys()),
                    "input_shape": tuple(feed["input"].shape),
                    "h_shape": tuple(feed["h"].shape),
                    "c_shape": tuple(feed["c"].shape),
                }
            )
            return [
                np.array([[0.12]], dtype=np.float32),
                np.zeros((1, 1, 128), dtype=np.float32),
                np.zeros((1, 1, 128), dtype=np.float32),
            ]

    monkeypatch.setitem(sys.modules, "onnxruntime", _make_fake_ort(_FakeV6Session))
    adapter_v6 = LocalAudioSpeechAdapter(sherpa_models_dir=tmp_path / "empty_sherpa")
    silent_frame = AudioFrame(pcm16=b"\x00\x00" * 512, sample_rate=16000)
    assert abs(adapter_v6.speech_probability(silent_frame) - 0.12) < 1e-5
    assert adapter_v6._vad_backend == "onnx_silero"
    assert adapter_v6._vad_model._schema == "v6"
    assert seen_v6_calls == [
        {
            "keys": ["c", "h", "input"],
            "input_shape": (1, 576),
            "h_shape": (1, 1, 128),
            "c_shape": (1, 1, 128),
        }
    ]

    # 4) When onnxruntime is unavailable, onnx_vad_ready is False and adapter falls back cleanly to RMS VAD
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    adapter_rms = LocalAudioSpeechAdapter(sherpa_models_dir=sherpa_dir)
    assert adapter_rms.probe_capabilities()["onnx_vad_ready"] is False
    assert adapter_rms.speech_probability(silent_frame) == 0.0
    loud_frame = AudioFrame(pcm16=b"\x00\x20" * 512, sample_rate=16000)
    assert adapter_rms.speech_probability(loud_frame) > 0.5
    assert adapter_rms._vad_backend == "rms"


class _FakeWhisperSeg:
    def __init__(self, text: str) -> None:
        self.text = text


def _make_fake_whisper_module(
    calls: list[dict[str, Any]],
    outputs: list[str],
) -> Any:
    import types

    class _FakeWhisperModel:
        def __init__(self, model_size: str, **kwargs: Any) -> None:
            self.model_size = model_size
            self.kwargs = kwargs

        def transcribe(self, audio: Any, **kwargs: Any) -> tuple[list[_FakeWhisperSeg], Any]:
            _ = audio
            calls.append({"size": self.model_size, **kwargs})
            text = outputs.pop(0) if len(outputs) > 1 else outputs[0]
            return ([_FakeWhisperSeg(text)], None)

    mod = types.ModuleType("faster_whisper")
    mod.WhisperModel = _FakeWhisperModel  # type: ignore[attr-defined]
    return mod


@pytest.mark.asyncio
async def test_local_adapter_sherpa_vi_decoding_and_missing_model_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging
    import sys
    import types

    from voice_station.local_adapter import LocalAudioSpeechAdapter

    # 1) Sherpa-ONNX Vietnamese Zipformer inside nested model folder decodes cleanly
    sherpa_dir = tmp_path / "sherpa"
    nested = sherpa_dir / "sherpa-onnx-zipformer-vi-30M-int8-2026-02-09"
    nested.mkdir(parents=True, exist_ok=True)
    for fname in (
        "encoder-epoch-12-avg-8.int8.onnx",
        "decoder-epoch-12-avg-8.onnx",
        "joiner-epoch-12-avg-8.int8.onnx",
        "tokens.txt",
    ):
        (nested / fname).write_bytes(b"fake")

    from_transducer_kwargs: list[dict[str, Any]] = []

    class _FakeStreamResult:
        text = "  Aegis ơi bật đèn phòng khách  "

    class _FakeStream:
        def __init__(self) -> None:
            self.result = _FakeStreamResult()
            self.waveforms: list[tuple[int, int]] = []

        def accept_waveform(self, sr: int, samples: Any) -> None:
            self.waveforms.append((sr, len(samples)))

    class _FakeOfflineRecognizer:
        @classmethod
        def from_transducer(cls, **kwargs: Any) -> "_FakeOfflineRecognizer":
            from_transducer_kwargs.append(dict(kwargs))
            return cls()

        def create_stream(self) -> _FakeStream:
            return _FakeStream()

        def decode_stream(self, stream: _FakeStream) -> None:
            assert len(stream.waveforms) == 1

    fake_sherpa = types.ModuleType("sherpa_onnx")
    fake_sherpa.OfflineRecognizer = _FakeOfflineRecognizer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sherpa_onnx", fake_sherpa)

    whisper_calls: list[dict[str, Any]] = []
    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        _make_fake_whisper_module(whisper_calls, ["Aegis ơi mở quạt"]),
    )

    adapter = LocalAudioSpeechAdapter(
        sherpa_models_dir=sherpa_dir,
        whisper_cache_dir=tmp_path / "whisper_cache_unused",
    )
    assert adapter.cpu_threads == 4
    pcm = b"\x01\x02" * 512
    text = await adapter.transcribe(pcm, 16000, language="vi", model="sherpa-vi", initial_prompt="Aegis")
    assert text == "Aegis ơi bật đèn phòng khách"
    assert adapter.active_stt_engine == "sherpa-onnx:zipformer-vi-30M(int8,t=4)"
    assert whisper_calls == []
    assert len(from_transducer_kwargs) == 1
    assert from_transducer_kwargs[0]["num_threads"] == 4
    assert from_transducer_kwargs[0]["encoder"].endswith("encoder-epoch-12-avg-8.int8.onnx")
    assert from_transducer_kwargs[0]["tokens"].endswith("tokens.txt")

    # 2) Missing Zipformer model files gracefully fall back to faster-whisper and warn once
    caplog.set_level(logging.WARNING, logger="voice_station.local_adapter")
    empty_adapter = LocalAudioSpeechAdapter(
        sherpa_models_dir=tmp_path / "missing_sherpa",
        whisper_cache_dir=tmp_path / "whisper_cache",
    )
    t1 = await empty_adapter.transcribe(pcm, 16000, language="vi", model="sherpa-vi", initial_prompt="Aegis")
    t2 = await empty_adapter.transcribe(pcm, 16000, language="vi", model="sherpa-vi", initial_prompt="Aegis")
    assert t1 == "Aegis ơi mở quạt"
    assert t2 == "Aegis ơi mở quạt"
    assert empty_adapter.active_stt_engine == "faster-whisper:base(int8,t=4,fallback)"
    assert len(whisper_calls) == 2
    assert whisper_calls[0]["size"] == "base"
    fallback_warnings = [r for r in caplog.records if "sherpa" in r.getMessage().lower()]
    assert len(fallback_warnings) == 1


@pytest.mark.asyncio
async def test_local_adapter_whisper_small_vad_filter_initial_prompt_and_hallucination_filter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    from voice_station.local_adapter import LocalAudioSpeechAdapter, filter_stt_hallucination

    # Direct unit checks on hallucination filter (Vietnamese + English YouTube spam vs real commands & polite follow-ups)
    for hallucination in (
        "Hãy subscribe cho kênh Ghiền Mì Gõ để không bỏ lỡ những video hấp dẫn",
        "Subscribe cho kênh Ghiền Mì Gõ",
        "Đừng quên đăng ký kênh và nhấn chuông thông báo nhé",
        "Cảm ơn các bạn đã theo dõi và hẹn gặp lại!",
        "Thank you for watching!",
        "Thanks for watching.",
        "Please subscribe",
        "Subtitles by the Amara.org community",
        "amara.org",
        "Please like and subscribe to my channel",
    ):
        assert filter_stt_hallucination(hallucination) == "", f"Should suppress: {hallucination}"

    for real_cmd in (
        "Aegis ơi bật đèn phòng khách",
        "Aegis ơi cảm ơn bạn nhé",
        "Aegis ơi mở kênh tin tức hôm nay",
        "Aegis ơi tìm kênh ghiền mì gõ",
        "Aegis ơi mở La La School",
        "Aegis ơi dịch câu thank you for watching",
        "Cảm ơn",
        "Hẹn gặp lại",
        "Thank you",
        "Thanks",
        "What time is it right now?",
    ):
        assert filter_stt_hallucination(real_cmd) == real_cmd, f"Should keep: {real_cmd}"

    # End-to-end Whisper 'small' path: vad_filter=True, condition_on_previous_text=False, initial_prompt, hallucination dropped
    recorded: list[dict[str, Any]] = []
    scripted_outputs = [
        "Hãy subscribe cho kênh Ghiền Mì Gõ để không bỏ lỡ những video hấp dẫn",
        "Aegis ơi kiểm tra nhiệt độ phòng khách",
    ]
    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        _make_fake_whisper_module(recorded, scripted_outputs),
    )

    adapter = LocalAudioSpeechAdapter(whisper_cache_dir=tmp_path / "whisper")
    pcm = b"\x01\x02" * 512

    out_hallucinated = await adapter.transcribe(
        pcm,
        16000,
        language="vi",
        model="small",
        initial_prompt="Aegis, ê gít",
    )
    assert out_hallucinated == ""
    assert adapter.active_stt_engine == "faster-whisper:small(int8,t=4)"
    assert recorded[0]["size"] == "small"
    assert recorded[0]["vad_filter"] is True
    assert recorded[0]["condition_on_previous_text"] is False
    assert recorded[0]["initial_prompt"] == "Aegis, ê gít"

    out_real = await adapter.transcribe(
        pcm,
        16000,
        language="vi",
        model="small",
        initial_prompt="",
    )
    assert out_real == "Aegis ơi kiểm tra nhiệt độ phòng khách"
    assert recorded[1]["initial_prompt"] is None


@pytest.mark.asyncio
async def test_worker_segmentation_preserves_preroll_after_short_burst_and_rejects_sparse_clicks(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_fake_chat_client(),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            echo_cooldown_frames=0,
            max_utterance_frames=80,
        ),
    )

    try:
        await worker.initialize()

        # (a) Short discarded burst (5 speech frames < 12) followed by 25 tagged silence frames
        #     MUST still populate pre-roll so an utterance starting on the very next frame keeps pre-roll!
        burst = _speech_frames(5, vad=0.9)
        trailing_silence = [
            AudioFrame(pcm16=bytes([100 + i]) * 1024, sample_rate=16000, vad_hint=0.05)
            for i in range(25)
        ]
        real_speech = [
            AudioFrame(pcm16=b"\xcc" * 1024, sample_rate=16000, vad_hint=0.92)
            for _ in range(12)
        ]
        end_silence = _silence_frames(25, vad=0.05)

        seq_a = burst + trailing_silence + real_speech + end_silence
        port.mic_frames.extend(seq_a)
        port.transcriptions.append("Aegis ơi bật đèn")
        for _ in range(len(seq_a)):
            await worker.step_once()

        assert len(port.transcribe_calls) == 1
        captured_pcm = port.transcribe_calls[0]["pcm16"]
        expected_preroll = b"".join(f.pcm16 for f in trailing_silence[-10:])
        assert captured_pcm.startswith(expected_preroll)
        assert len(captured_pcm) == (10 + 12 + 25) * 1024

        # (b) Sparse isolated clicks (2 speech frames every 15 silence frames x 10) NEVER trigger STT
        port.transcribe_calls.clear()
        sparse_small_clicks: list[AudioFrame] = []
        for _ in range(10):
            sparse_small_clicks.extend(_speech_frames(2, vad=0.92))
            sparse_small_clicks.extend(_silence_frames(15, vad=0.05))
        sparse_small_clicks.extend(_silence_frames(25, vad=0.05))
        port.mic_frames.extend(sparse_small_clicks)
        for _ in range(len(sparse_small_clicks)):
            await worker.step_once()
        assert port.transcribe_calls == []

        # (c) Larger sparse bursts (4 speech frames every 15 silence frames x 8) stay bounded by
        #     max_utterance_frames (80) and are discarded by speech-density check without calling STT
        sparse_medium_bursts: list[AudioFrame] = []
        for _ in range(8):
            sparse_medium_bursts.extend(_speech_frames(4, vad=0.92))
            sparse_medium_bursts.extend(_silence_frames(15, vad=0.05))
        sparse_medium_bursts.extend(_silence_frames(25, vad=0.05))
        port.mic_frames.extend(sparse_medium_bursts)
        max_seen_buffered = 0
        for _ in range(len(sparse_medium_bursts)):
            await worker.step_once()
            max_seen_buffered = max(max_seen_buffered, worker._buffered_frame_count)
        assert max_seen_buffered < worker.options.max_utterance_frames
        assert port.transcribe_calls == []
    finally:
        await worker.aclose()


@pytest.mark.asyncio
async def test_worker_reports_sherpa_fallback_before_first_utterance_and_resets_on_hot_reload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    from voice_station.local_adapter import LocalAudioSpeechAdapter

    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_fake_chat_client(),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    heartbeats: list[dict[str, Any]] = []
    orig_send_hb = client.send_heartbeat

    async def _tracking_hb(payload: dict[str, Any]) -> dict[str, Any]:
        heartbeats.append(dict(payload))
        return await orig_send_hb(payload)

    client.send_heartbeat = _tracking_hb  # type: ignore[method-assign]

    # Adapter has missing Sherpa model dir -> should report fallback even before first utterance
    adapter = LocalAudioSpeechAdapter(
        sherpa_models_dir=tmp_path / "missing_sherpa",
        whisper_cache_dir=tmp_path / "whisper_cache",
    )
    monkeypatch.setattr(
        adapter,
        "list_input_devices",
        lambda: [AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
    )
    monkeypatch.setattr(
        adapter,
        "list_output_devices",
        lambda: [AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )
    monkeypatch.setattr(adapter, "open_input", lambda device_id="": None)
    monkeypatch.setattr(adapter, "open_output", lambda device_id="": None)

    worker = VoiceStationWorker(
        port=adapter,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            heartbeat_interval_seconds=9999.0,
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            echo_cooldown_frames=0,
        ),
    )

    try:
        await worker.initialize()
        assert worker.config.stt_model == "sherpa-vi"
        assert heartbeats[-1]["active_stt_engine"] == "faster-whisper:base(int8,fallback)"

        # When transcribe() executes and transitions active_stt_engine (e.g. includes t=4),
        # _live_snapshot() detects the engine label change and pushes an immediate heartbeat.
        whisper_calls: list[dict[str, Any]] = []
        monkeypatch.setitem(
            sys.modules,
            "faster_whisper",
            _make_fake_whisper_module(whisper_calls, [""]),
        )
        hb_before_stt = len(heartbeats)
        await worker._handle_utterance(b"\x01\x02" * 512, 16000)
        assert len(heartbeats) == hb_before_stt + 1
        assert heartbeats[-1]["active_stt_engine"] == "faster-whisper:base(int8,t=4,fallback)"

        # Owner switches stt_model to "small" -> hot-reload resets port.active_stt_engine and pushes heartbeat
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as owner_http:
            upd = await owner_http.put(
                "/api/v1/voice-station/settings",
                headers={"Authorization": "Bearer tok_owner"},
                json={"stt_model": "small"},
            )
            assert upd.status_code == 200

        hb_before_reload = len(heartbeats)
        await worker.refresh_config()
        assert adapter.active_stt_engine == ""
        assert len(heartbeats) == hb_before_reload + 1
        assert heartbeats[-1]["active_stt_engine"] == "faster-whisper:small(int8)"
    finally:
        await worker.aclose()


def test_local_adapter_sherpa_and_vad_paths_reject_boundary_escapes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import sys

    from voice_station.local_adapter import LocalAudioSpeechAdapter

    sherpa_dir = tmp_path / "sherpa"
    sherpa_dir.mkdir(parents=True, exist_ok=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True, exist_ok=True)

    outside_vad = outside_dir / "silero_vad.onnx"
    outside_vad.write_bytes(b"outside-vad")
    for fname in (
        "encoder-epoch-12-avg-8.int8.onnx",
        "decoder-epoch-12-avg-8.onnx",
        "joiner-epoch-12-avg-8.int8.onnx",
        "tokens.txt",
    ):
        (outside_dir / fname).write_bytes(b"outside-model")

    # Disable bundled faster-whisper fallback so _resolve_onnx_vad_model_path only inspects sherpa_models_dir
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", None)

    # 1) Escaping subdirectory link (real symlink on POSIX or directory junction on Windows)
    link_subdir = sherpa_dir / "escaped_subdir"
    created_dir_link = False
    try:
        os.symlink(outside_dir, link_subdir, target_is_directory=True)
        created_dir_link = True
    except OSError:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(outside_dir), str(link_subdir))
            created_dir_link = True
    assert created_dir_link is True

    adapter = LocalAudioSpeechAdapter(sherpa_models_dir=sherpa_dir)
    assert adapter._resolve_sherpa_vi_files() is None
    assert adapter._resolve_onnx_vad_model_path() is None

    # 2) Escaping file-level symlinks (direct silero_vad.onnx and transducer tokens/onnx inside sherpa_dir)
    in_dir_vad = sherpa_dir / "silero_vad.onnx"
    in_dir_tokens = sherpa_dir / "tokens.txt"
    in_dir_enc = sherpa_dir / "encoder.int8.onnx"
    in_dir_dec = sherpa_dir / "decoder.onnx"
    in_dir_join = sherpa_dir / "joiner.int8.onnx"
    for p in (in_dir_vad, in_dir_tokens, in_dir_enc, in_dir_dec, in_dir_join):
        p.write_bytes(b"placeholder")

    orig_resolve = Path.resolve
    resolved_sherpa_dir = orig_resolve(sherpa_dir)
    escape_map = {
        str(resolved_sherpa_dir / "silero_vad.onnx"): outside_vad,
        str(resolved_sherpa_dir / "encoder.int8.onnx"): outside_dir / "encoder-epoch-12-avg-8.int8.onnx",
    }
    escape_hits = 0

    def _escaping_resolve(self: Path, strict: bool = False) -> Path:
        nonlocal escape_hits
        target = escape_map.get(str(self))
        if target is not None:
            escape_hits += 1
            return orig_resolve(target, strict=strict)
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _escaping_resolve)
    assert adapter._resolve_onnx_vad_model_path() is None
    assert adapter._resolve_sherpa_vi_files() is None
    assert escape_hits >= 2


def test_wake_matching_accepts_vietnamese_hey_variants_and_strips_decoder_junk() -> None:
    from voice_station.local_adapter import _clean_stt_transcript
    from voice_station.wake import match_wake_name

    for spoken in ("HAY THIỆN", "Chào Thiện ơi bật đèn", "Ê Thiện bây giờ là mấy giờ"):
        m = match_wake_name(spoken, "Thiện", [])
        assert m.matched is True, f"Expected '{spoken}' to match wake_name='Thiện'"

    assert _clean_stt_transcript("<") == ""
    assert _clean_stt_transcript("<unk> <> ...") == ""
    assert _clean_stt_transcript("<unk> BẠN ƠI BÂY GIỜ LÀ MẤY GIỜ") == "BẠN ƠI BÂY GIỜ LÀ MẤY GIỜ"


@pytest.mark.asyncio
async def test_owner_mic_test_end_to_end_captures_levels_vad_and_transcript(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    now_holder = [1_700_000_000.0]

    def _clock() -> float:
        return now_holder[0]

    app = create_app(
        settings=settings,
        chat_client=_make_fake_chat_client(),
        embed_fn=_const_embed,
        voice_station_clock=_clock,
    )
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
        headers={"Authorization": "Bearer tok_owner"},
    ) as owner_http:
        put_resp = await owner_http.put(
            "/api/v1/voice-station/settings",
            json={"wake_name": "Thiện", "stt_model": "sherpa-vi"},
        )
        assert put_resp.status_code == 200

        # Non-Owner User is denied 403 on test-mic endpoints
        non_owner_resp = await owner_http.post(
            "/api/v1/voice-station/test-mic",
            headers={"Authorization": "Bearer tok_alice"},
            json={"station_id": "living_room", "duration_seconds": 2.0},
        )
        assert non_owner_resp.status_code == 403

        port = FakeAudioSpeechPort(
            input_devices=[AudioDeviceInfo(id="0", name="Test Mic", is_default=True)],
            output_devices=[AudioDeviceInfo(id="1", name="Test Speaker", is_default=True)],
            mic_frames=[
                AudioFrame(pcm16=b"\x00\x20" * 512, sample_rate=16000, vad_hint=0.92)
                for _ in range(70)
            ],
            transcriptions=["HAY THIỆN BÂY GIỜ LÀ MẤY GIỜ"],
            active_stt_engine="sherpa-onnx:zipformer-vi-30M(int8,t=4)",
        )
        client = VoiceStationCoreClient(
            base_url="http://testserver",
            token="tok_station_secret",
            transport=transport,
        )
        worker = VoiceStationWorker(
            client=client,
            port=port,
            options=WorkerOptions(
                station_id="living_room",
                room_area="Phòng khách",
                heartbeat_interval_seconds=60.0,
                playback_poll_interval_seconds=0.5,
            ),
            clock=_clock,
        )
        try:
            await worker.initialize()

            start_resp = await owner_http.post(
                "/api/v1/voice-station/test-mic",
                json={"station_id": "living_room", "duration_seconds": 2.0},
            )
            assert start_resp.status_code == 200
            test_id = start_resp.json()["test"]["test_id"]

            now_holder[0] += 1.0
            await worker.step_once()

            result_resp = await owner_http.get(f"/api/v1/voice-station/test-mic/{test_id}")
            assert result_resp.status_code == 200
            test_data = result_resp.json()["test"]
            assert test_data["status"] == "completed"
            assert test_data["transcript"] == "HAY THIỆN BÂY GIỜ LÀ MẤY GIỜ"
            assert test_data["wake_matched"] is True
            assert test_data["wake_name"] == "Thiện"
            assert test_data["peak_level"] > 0.2
            assert test_data["rms_level"] > 0.2
            assert test_data["max_vad_prob"] >= 0.9
            assert "wake" in port.cues_played
            assert "processing" in port.cues_played
        finally:
            await worker.aclose()


@pytest.mark.asyncio
async def test_short_wake_activation_with_inter_syllable_dip_vs_click_rejection_and_6s_wake_timeout(
    tmp_path: Path,
) -> None:
    seen_llm: list[str] = []
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(seen_llm),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )
    defaults = WorkerOptions(station_id="living_room")
    assert defaults.min_speech_frames == 6
    assert defaults.follow_up_timeout_frames == 250
    assert defaults.continuation_timeout_frames == 200
    assert defaults.session_idle_ttl_seconds == 120.0

    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            echo_cooldown_frames=0,
            continuation_timeout_frames=0,
        ),
    )

    try:
        await worker.initialize()

        # 1) Isolated transient clicks (< 6 frames / < ~192ms) and sparse clicks are still ignored
        port.mic_frames.extend(_speech_frames(5, vad=0.92) + _silence_frames(25, vad=0.05))
        for _ in range(30):
            await worker.step_once()
        assert port.transcribe_calls == []

        sparse_clicks: list[AudioFrame] = []
        for _ in range(6):
            sparse_clicks.extend(_speech_frames(2, vad=0.92) + _silence_frames(8, vad=0.05))
        sparse_clicks.extend(_silence_frames(25, vad=0.05))
        port.mic_frames.extend(sparse_clicks)
        for _ in range(len(sparse_clicks)):
            await worker.step_once()
        assert port.transcribe_calls == []

        # 2) Short 2-syllable wake call (~0.2s active speech with brief 4-frame inter-syllable dip)
        #    passes segmentation and triggers wake chime -> listening!
        split_wake = (
            _speech_frames(2, vad=0.92)
            + _silence_frames(4, vad=0.05)  # ~128ms inter-syllable dip (< blip_silence_limit=6)
            + _speech_frames(4, vad=0.92)  # total 6 speech frames (~192ms), density 6/10 = 0.60
            + _silence_frames(25, vad=0.05)
        )
        port.mic_frames.extend(split_wake)
        port.transcriptions.append("Aegis")
        for _ in range(len(split_wake)):
            await worker.step_once()

        assert len(port.transcribe_calls) == 1
        assert port.cues_played == ["wake"]
        assert worker.listening_state == "listening"

        # 3) Speaker pauses ~4.8s (150 silence frames, well past old 60-frame / 1.92s cutoff)
        #    before speaking command -> station is STILL listening and handles the command!
        port.mic_frames.extend(
            _silence_frames(150, vad=0.05)
            + _speech_frames(6, vad=0.92)
            + _silence_frames(25, vad=0.05)
        )
        port.transcriptions.append("Mấy giờ rồi")
        for _ in range(150 + 6 + 25):
            await worker.step_once()

        assert len(seen_llm) == 1
        assert "Mấy giờ rồi" in seen_llm[0]
        assert port.cues_played == ["wake", "processing"]
        assert port.synthesized_calls[0]["engine"] == "piper"

        # 4) Wake-only call with full 185-frame (~5.92s) silence plays "error" cue only on timeout
        port.cues_played.clear()
        wake_frames = _speech_frames(6, vad=0.92) + _silence_frames(25, vad=0.05)
        port.mic_frames.extend(wake_frames)
        port.transcriptions.append("Aegis")
        for _ in range(len(wake_frames)):
            await worker.step_once()
        assert worker.listening_state == "listening"
        assert port.cues_played == ["wake"]

        port.mic_frames.extend(_silence_frames(249, vad=0.05))
        for _ in range(249):
            await worker.step_once()
        assert worker.listening_state == "listening"
        assert port.cues_played == ["wake"]

        port.mic_frames.extend(_silence_frames(1, vad=0.05))
        await worker.step_once()
        assert worker.listening_state == "idle"
        assert port.cues_played == ["wake", "error"]
    finally:
        await worker.aclose()


def test_local_adapter_drain_input_discards_stale_buffered_frames() -> None:
    from voice_station.local_adapter import LocalAudioSpeechAdapter

    adapter = LocalAudioSpeechAdapter()
    for _ in range(5):
        adapter._input_queue.put_nowait(b"\x00\x00" * 512)
    assert adapter.drain_input() == 5
    assert adapter.drain_input() == 0


@pytest.mark.asyncio
async def test_multi_turn_session_continuity_reuses_session_within_2m_and_resets_after_expiry(
    tmp_path: Path,
) -> None:
    now = [1_700_000_000.0]

    def _clock() -> float:
        return now[0]

    seen_llm: list[str] = []
    seen_payloads: list[list[dict[str, Any]]] = []
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(seen_llm, seen_payloads=seen_payloads),
        embed_fn=_const_embed,
        voice_station_clock=_clock,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    submitted_sessions = _attach_session_tracker(client)

    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            echo_cooldown_frames=0,
            continuation_timeout_frames=0,
            heartbeat_interval_seconds=9999.0,
        ),
        clock=_clock,
    )

    try:
        await worker.initialize()

        # Turn 1: fresh Session
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi bật đèn phòng khách")
        for _ in range(4):
            await worker.step_once()
        assert len(submitted_sessions) == 1
        req1, resp1 = submitted_sessions[0]
        assert req1 is None
        assert resp1

        # Turn 2 (+60s, within 120s TTL): reuses Session from Turn 1 and carries prior context to LLM
        now[0] += 60.0
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi giảm độ sáng xuống 50%")
        for _ in range(4):
            await worker.step_once()
        assert len(submitted_sessions) == 2
        req2, resp2 = submitted_sessions[1]
        assert req2 == resp1
        assert resp2 == resp1
        turn2_history = " ".join(str(m.get("content") or "") for m in seen_payloads[1])
        assert "bật đèn phòng khách" in turn2_history

        # Turn 3 (+120s exact boundary): still reuses Session
        now[0] += 120.0
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi đèn đang ở mức nào")
        for _ in range(4):
            await worker.step_once()
        assert len(submitted_sessions) == 3
        req3, resp3 = submitted_sessions[2]
        assert req3 == resp1
        assert resp3 == resp1

        # Turn 4 (+121s > 120s TTL): expired -> starts fresh Session without prior context
        now[0] += 121.0
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi hôm nay trời thế nào")
        for _ in range(4):
            await worker.step_once()
        assert len(submitted_sessions) == 4
        req4, resp4 = submitted_sessions[3]
        assert req4 is None
        assert resp4 and resp4 != resp1
        turn4_history = " ".join(str(m.get("content") or "") for m in seen_payloads[3])
        assert "bật đèn phòng khách" not in turn4_history

        # Trust boundary: Voice Station CANNOT attach to a private Owner Session (HTTP 403),
        # appends a signed 'denied' Receipt (ADR-0001/ADR-0008), AND worker resets stale session on 403!
        from app.security.receipts import list_recent_receipts

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            owner_chat = await http.post(
                "/api/v1/chat",
                headers={"Authorization": "Bearer tok_owner"},
                json={"message": "Ghi nhớ mã riêng tư"},
            )
            assert owner_chat.status_code == 200
            owner_sid = owner_chat.json()["session_id"]

            hijack = await http.post(
                "/api/v1/voice-station/turn",
                headers={"X-Voice-Station-Token": "tok_station_secret"},
                json={
                    "station_id": "living_room",
                    "room_area": "Phòng khách",
                    "transcript": "Đọc lại tin nhắn trước",
                    "session_id": owner_sid,
                },
            )
            assert hijack.status_code == 403

            audit = await http.get(
                "/api/v1/audit/verify",
                headers={"Authorization": "Bearer tok_owner"},
            )
            assert audit.status_code == 200
            assert audit.json()["valid"] is True

        denied_receipts = [
            r
            for r in list_recent_receipts(data_dir / "audit_receipts.jsonl", limit=100)
            if r.get("tool_name") == "voice_station_session_access"
            and r.get("outcome") == "denied"
            and r.get("session_id") == owner_sid
            and r.get("user_id") == "shared_room"
        ]
        assert len(denied_receipts) == 1

        # Worker stale-session recovery: 403 clears _active_session_id so next turn succeeds immediately
        worker._active_session_id = owner_sid
        worker._last_turn_epoch = now[0]
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi thử phiên bị lỗi")
        for _ in range(4):
            await worker.step_once()
        assert worker._active_session_id is None

        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi bật đèn bếp")
        for _ in range(4):
            await worker.step_once()
        assert len(submitted_sessions) == 5
        assert submitted_sessions[4][0] is None
        assert submitted_sessions[4][1].startswith("voice:")
    finally:
        await worker.aclose()


def test_conversation_end_phrase_matches_polite_closings_only() -> None:
    from voice_station.wake import is_conversation_end_phrase

    for phrase in (
        "cảm ơn",
        "Cám ơn!",
        "Cảm ơn nhé.",
        "cảm ơn nha",
        "thôi",
        "Thôi nhé!",
        "thôi nha",
        "dừng lại",
        "Tạm biệt!",
        "không cần nữa",
        "Thank you!",
        "thanks",
        "Stop.",
        "bye",
        "Goodbye!",
    ):
        assert is_conversation_end_phrase(phrase) is True, f"Expected end phrase: {phrase!r}"

    for non_end in (
        "",
        "   ",
        "cảm ơn bạn bật giúp đèn",
        "Cảm ơn nhé, cho tôi biết ngày mai trời thế nào",
        "Thank you, turn on the living room light",
        "Stop the music",
        "thôi bật quạt lên đi",
        "mấy giờ rồi",
    ):
        assert is_conversation_end_phrase(non_end) is False, f"Should NOT end conversation: {non_end!r}"


@pytest.mark.asyncio
async def test_post_reply_continuation_follow_up_quiet_timeout_end_phrase_and_self_echo(
    tmp_path: Path,
) -> None:
    now = [1_700_000_000.0]

    def _clock() -> float:
        return now[0]

    seen_llm: list[str] = []
    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(
            seen_llm,
            reply_factory=lambda msg: f"Nhiệt độ phòng khách đang là 26 độ, đã xử lý: {msg}",
        ),
        embed_fn=_const_embed,
        voice_station_clock=_clock,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    submitted_sessions = _attach_session_tracker(client)

    heartbeats: list[dict[str, Any]] = []
    orig_hb = client.send_heartbeat

    async def _tracking_hb(payload: dict[str, Any]) -> dict[str, Any]:
        heartbeats.append(dict(payload))
        return await orig_hb(payload)

    client.send_heartbeat = _tracking_hb  # type: ignore[method-assign]

    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            echo_cooldown_frames=2,
            continuation_timeout_frames=5,
            playback_poll_interval_seconds=0.5,
            heartbeat_interval_seconds=9999.0,
        ),
        clock=_clock,
    )

    try:
        await worker.initialize()

        # 1) Turn 1: wake + command -> after reply finishes, station enters continuation listening
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi phòng khách bao nhiêu độ")
        for _ in range(4):
            await worker.step_once()

        assert len(seen_llm) == 1
        assert len(port.played_texts) == 1
        assert worker.listening_state == "listening"
        assert worker.active_conversation is True
        assert port.cues_played == ["wake", "processing"]
        first_sid = submitted_sessions[0][1]
        assert first_sid

        # 2) Echo cooldown (2 frames) absorbs residual mic frames without burning continuation timeout
        port.mic_frames.extend(_speech_frames(2, vad=0.95))
        for _ in range(2):
            await worker.step_once()
        assert len(port.transcribe_calls) == 1  # cooldown gated before STT
        assert worker.listening_state == "listening"

        # 3) Residual self-echo right after cooldown is silently ignored without calling Core or aborting!
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Nhiệt độ phòng khách đang là 26 độ")
        for _ in range(4):
            await worker.step_once()
        assert len(seen_llm) == 1  # NOT sent to Assistant Core!
        assert worker.listening_state == "listening"
        assert worker.active_conversation is True
        assert "error" not in port.cues_played

        # 4) Queued Proactive Announcement yields while continuation listening is active!
        ann = app.state.voice_station_hub.enqueue_playback(
            "living_room",
            "Thông báo cửa sân sau vừa mở.",
            kind="proactive_announcement",
            ttl_seconds=120.0,
        )
        now[0] += 1.0
        await worker.step_once()
        assert len(port.played_texts) == 1  # yielded!
        assert worker.listening_state == "listening"

        # 5) Direct follow-up WITHOUT repeating wake name reuses same Session (no wake cue!)
        port.cues_played.clear()
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Vậy bật quạt lên nhé")
        for _ in range(4):
            await worker.step_once()

        assert len(seen_llm) == 2
        assert "Vậy bật quạt lên nhé" in seen_llm[1]
        assert port.cues_played == ["processing"]  # no wake chime, no error cue
        assert submitted_sessions[1][0] == first_sid
        assert submitted_sessions[1][1] == first_sid
        assert worker.listening_state == "listening"

        # Drain 2 echo cooldown frames
        port.mic_frames.extend(_silence_frames(2, vad=0.05))
        for _ in range(2):
            await worker.step_once()

        # 6) Follow-up WITH wake prefix strips wake prefix and still reuses same Session
        port.cues_played.clear()
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi tăng tốc độ quạt lên mức 2")
        for _ in range(4):
            await worker.step_once()
        assert len(seen_llm) == 3
        assert "tăng tốc độ quạt lên mức 2" in seen_llm[2]
        assert "aegis" not in seen_llm[2].lower()
        assert submitted_sessions[2][0] == first_sid

        # Drain 2 echo cooldown frames
        port.mic_frames.extend(_silence_frames(2, vad=0.05))
        for _ in range(2):
            await worker.step_once()

        # 7) Polite end phrase ("Cảm ơn nhé!") ends quietly -> idle (no Core call, no error cue),
        #    resets active Session, AND allows the yielded Proactive Announcement to play!
        port.cues_played.clear()
        hb_before_end = len(heartbeats)
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Cảm ơn nhé!")
        for _ in range(4):
            await worker.step_once()

        assert len(seen_llm) == 3  # NO Assistant Core call!
        assert port.cues_played == []  # NO error cue!
        assert worker.listening_state == "idle"
        assert worker.active_conversation is False
        assert any(h["listening_state"] == "idle" for h in heartbeats[hb_before_end:])

        # Yielded Proactive Announcement now plays immediately on next step since station is idle!
        await worker.step_once()
        assert ann["text"] in port.played_texts

        # Drain cooldown from announcement playback
        port.mic_frames.extend(_silence_frames(2, vad=0.05))
        for _ in range(2):
            await worker.step_once()

        # 8) Next turn after polite end phrase starts a FRESH Session (even though < 120s elapsed!)
        now[0] += 5.0
        port.cues_played.clear()
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi mấy giờ rồi")
        for _ in range(4):
            await worker.step_once()
        assert len(seen_llm) == 4
        assert submitted_sessions[3][0] is None
        second_sid = submitted_sessions[3][1]
        assert second_sid and second_sid != first_sid
        assert worker.listening_state == "listening"

        # Drain 2 echo cooldown frames, then stay silent for 5 continuation frames -> QUIET return to idle!
        port.cues_played.clear()
        port.mic_frames.extend(_silence_frames(2 + 5, vad=0.05))
        for _ in range(2 + 5):
            await worker.step_once()
        assert worker.listening_state == "idle"
        assert worker.active_conversation is False
        assert port.cues_played == []  # NO error cue on continuation timeout!

        # 9) After quiet timeout (within 120s), Session is STILL preserved on the next wake turn,
        #    and an empty STT result during continuation also returns quietly without error cue!
        now[0] += 10.0
        port.cues_played.clear()
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi hôm nay thứ mấy")
        for _ in range(4):
            await worker.step_once()
        assert len(seen_llm) == 5
        assert submitted_sessions[4][0] == second_sid
        assert worker.listening_state == "listening"

        port.cues_played.clear()
        port.mic_frames.extend(
            _silence_frames(2, vad=0.05)  # echo cooldown
            + _speech_frames(2, vad=0.9)
            + _silence_frames(2, vad=0.05)
        )
        port.transcriptions.append("")  # empty STT during continuation
        for _ in range(6):
            await worker.step_once()
        assert worker.listening_state == "idle"
        assert port.cues_played == []  # quiet return, NO error cue!
    finally:
        await worker.aclose()


def test_self_echo_uses_token_overlap_and_preserves_short_replies() -> None:
    from voice_station.wake import is_probable_self_echo

    # Word-token matching never matches inside another word (even with min_words=1)
    assert is_probable_self_echo("thoi", "thoitiet", min_words=1) is False
    assert is_probable_self_echo("on", "salon", min_words=1) is False

    # Short 1-3 word replies & confirmations are NOT falsely dropped as self-echo
    for short_reply in ("Có", "Không", "Thôi", "Bật đèn", "Bật điều hòa", "Có, bật điều hòa"):
        assert (
            is_probable_self_echo(short_reply, "Bạn có muốn tôi bật điều hòa không?") is False
        ), f"Should NOT treat {short_reply!r} as self-echo"
    assert is_probable_self_echo("Thôi", "Thời tiết hôm nay nắng nhẹ") is False

    # Genuine multi-word residual playback echoes ARE rejected
    assert (
        is_probable_self_echo(
            "tám giờ sáng trời nắng nhẹ",
            "Hiện tại là tám giờ sáng trời nắng nhẹ",
        )
        is True
    )
    assert (
        is_probable_self_echo(
            "Nhiệt độ phòng khách đang là 26 độ",
            "Nhiệt độ phòng khách đang là 26 độ, đã xử lý yêu cầu.",
        )
        is True
    )


@pytest.mark.asyncio
async def test_continuation_end_phrase_and_short_followups_not_swallowed_by_self_echo(
    tmp_path: Path,
) -> None:
    seen_llm: list[str] = []
    replies = [
        "Bạn có muốn tôi bật điều hòa không?",
        "Thời tiết hôm nay nắng nhẹ, thời gian cập nhật lúc 8 giờ sáng.",
        "Đã bật điều hòa phòng khách lên 25 độ.",
    ]

    def _reply_for(_msg: str) -> str:
        return replies.pop(0) if replies else "Đã xong."

    data_dir = tmp_path / "data"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=data_dir / "workspace_sandbox",
        API_TOKENS="tok_owner:owner",
        VOICE_STATION_TOKEN="tok_station_secret",
    )
    app = create_app(
        settings=settings,
        chat_client=_make_tracking_chat_client(seen_llm, reply_factory=_reply_for),
        embed_fn=_const_embed,
    )
    transport = httpx.ASGITransport(app=app)
    client = VoiceStationCoreClient(
        base_url="http://testserver",
        token="tok_station_secret",
        transport=transport,
    )
    submitted_sessions = _attach_session_tracker(client)
    port = FakeAudioSpeechPort(
        input_devices=[AudioDeviceInfo(id="mic-0", name="Mic", is_default=True)],
        output_devices=[AudioDeviceInfo(id="spk-0", name="Speaker", is_default=True)],
    )
    worker = VoiceStationWorker(
        port=port,
        client=client,
        options=WorkerOptions(
            station_id="living_room",
            min_speech_frames=2,
            end_of_speech_silence_frames=2,
            echo_cooldown_frames=0,
            continuation_timeout_frames=10,
            heartbeat_interval_seconds=9999.0,
        ),
    )

    try:
        await worker.initialize()

        # Turn 1: assistant asks "Bạn có muốn tôi bật điều hòa không?"
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi phòng nóng quá")
        for _ in range(4):
            await worker.step_once()
        assert len(seen_llm) == 1
        assert worker.listening_state == "listening"
        sid1 = submitted_sessions[0][1]

        # (b1) Short follow-up "Có" is submitted to Assistant Core (NOT dropped as self-echo!)
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Có")
        for _ in range(4):
            await worker.step_once()
        assert len(seen_llm) == 2
        assert seen_llm[1] == "Có"
        assert submitted_sessions[1][0] == sid1
        # Reply 2 mentions "Thời tiết ... thời gian ..."
        assert worker.listening_state == "listening"

        # (a) Saying "Thôi" after a reply mentioning "thời tiết" / "thời gian" cleanly ends
        #     the conversation and resets _active_session_id without calling Assistant Core!
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Thôi")
        for _ in range(4):
            await worker.step_once()
        assert len(seen_llm) == 2  # NOT sent to Assistant Core
        assert worker.listening_state == "idle"
        assert worker.active_conversation is False
        assert worker._active_session_id is None

        # (b2) Fresh turn asking "Bạn có muốn tôi bật điều hòa không?" -> "Bật điều hòa" submitted!
        replies.insert(0, "Bạn có muốn tôi bật điều hòa không?")
        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Aegis ơi kiểm tra nhiệt độ")
        for _ in range(4):
            await worker.step_once()
        assert len(seen_llm) == 3
        sid2 = submitted_sessions[2][1]
        assert sid2 != sid1

        port.mic_frames.extend(_speech_frames(2, vad=0.9) + _silence_frames(2, vad=0.05))
        port.transcriptions.append("Bật điều hòa")
        for _ in range(4):
            await worker.step_once()
        assert len(seen_llm) == 4
        assert seen_llm[3] == "Bật điều hòa"
        assert submitted_sessions[3][0] == sid2
    finally:
        await worker.aclose()







from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class AudioDeviceInfo:
    id: str
    name: str
    is_default: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "is_default": self.is_default,
        }


@dataclass(frozen=True, slots=True)
class AudioFrame:
    """Single fixed-size PCM16 mono audio frame (typically 512 samples @ 16kHz)."""

    pcm16: bytes
    sample_rate: int = 16000
    vad_hint: float | None = None
    is_echo: bool = False


@dataclass(frozen=True, slots=True)
class SynthesizedAudio:
    pcm16: bytes
    sample_rate: int
    engine: str
    text: str


@runtime_checkable
class AudioSpeechPort(Protocol):
    """Single clean seam isolating hardware audio I/O, VAD, STT, and TTS."""

    active_stt_engine: str
    active_tts_engine: str

    def list_input_devices(self) -> list[AudioDeviceInfo]: ...

    def list_output_devices(self) -> list[AudioDeviceInfo]: ...

    def open_input(self, device_id: str = "") -> None: ...

    def open_output(self, device_id: str = "") -> None: ...

    def close(self) -> None: ...

    async def read_mic_frame(self, timeout_seconds: float = 0.05) -> AudioFrame | None: ...

    def speech_probability(self, frame: AudioFrame) -> float: ...

    async def transcribe(
        self,
        pcm16: bytes,
        sample_rate: int,
        *,
        language: str = "vi",
        model: str = "sherpa-vi",
        initial_prompt: str = "",
    ) -> str: ...

    async def play_cue(self, cue_name: str, *, output_device: str = "") -> None: ...

    async def synthesize(
        self,
        text: str,
        *,
        engine: str = "piper",
        voice: str = "",
        language: str = "vi",
    ) -> SynthesizedAudio: ...

    async def play_audio(
        self,
        audio: SynthesizedAudio,
        *,
        cancel_event: asyncio.Event,
        output_device: str = "",
    ) -> bool:
        """Play synthesized audio until completion (True) or cancellation (False)."""
        ...

    def stop_playback(self) -> None: ...

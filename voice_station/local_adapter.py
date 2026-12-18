from __future__ import annotations

import asyncio
import io
import logging
import math
import queue
import struct
import threading
import wave
from pathlib import Path
from typing import Any

from voice_station.port import AudioDeviceInfo, AudioFrame, SynthesizedAudio

logger = logging.getLogger("voice_station.local_adapter")

SAMPLE_RATE = 16000
FRAME_SAMPLES = 512  # 32ms @ 16kHz (Silero VAD native window size)


def _clamp_cpu_threads(raw: int) -> int:
    return max(1, min(int(raw), 8))


_CUE_PATTERNS: dict[str, tuple[tuple[float, float, float], ...]] = {
    "wake": ((660.0, 0.065, 0.18), (880.0, 0.085, 0.18)),
    "processing": ((520.0, 0.070, 0.14),),
    "error": ((390.0, 0.080, 0.18), (280.0, 0.100, 0.18)),
}


def _generate_cue_pcm16(cue_name: str, sample_rate: int = 16000) -> bytes:
    """Synthesize a short PCM16 acoustic cue (wake, processing, or error) with no external assets."""
    notes = _CUE_PATTERNS.get(str(cue_name or "").strip().lower(), _CUE_PATTERNS["wake"])
    buf = bytearray()
    for freq, duration, amplitude in notes:
        n_samples = int(sample_rate * duration)
        for i in range(n_samples):
            env = math.sin(math.pi * i / max(1, n_samples - 1))
            val = int(amplitude * env * math.sin(2.0 * math.pi * freq * i / sample_rate) * 32767)
            buf.extend(struct.pack("<h", max(-32768, min(32767, val))))
    return bytes(buf)


def _rms_energy_probability(pcm16: bytes) -> float:
    """Lightweight fallback VAD probability if silero_vad is not installed."""
    n = len(pcm16) // 2
    if n <= 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", pcm16[: n * 2])
    mean_sq = sum(s * s for s in samples) / n
    rms = math.sqrt(mean_sq) / 32768.0
    # Smoothly map typical speech RMS (~0.02-0.15) into 0.0..1.0
    return min(1.0, max(0.0, rms * 12.0))


class LocalAudioSpeechAdapter:
    """Cross-platform (Windows & Linux) local hardware/ML adapter behind AudioSpeechPort.

    All optional heavy/hardware libraries (sounddevice, silero_vad, faster_whisper,
    piper, edge_tts) are imported lazily so the worker can run, report degraded status,
    and be tested cleanly even when optional voice dependencies or audio hardware are absent.
    """

    def __init__(
        self,
        *,
        cpu_threads: int = 2,
        piper_models_dir: Path | str = "./data/voice_models/piper",
        whisper_cache_dir: Path | str = "./data/voice_models/whisper",
        sample_rate: int = SAMPLE_RATE,
        frame_samples: int = FRAME_SAMPLES,
    ) -> None:
        self.cpu_threads = _clamp_cpu_threads(cpu_threads)
        self.piper_models_dir = Path(piper_models_dir)
        self.whisper_cache_dir = Path(whisper_cache_dir)
        self.sample_rate = sample_rate
        self.frame_samples = frame_samples

        self.active_stt_engine: str = "faster-whisper:base(int8)"
        self.active_tts_engine: str = "piper"

        self._sd: Any = None
        self._input_stream: Any = None
        self._input_queue: queue.Queue[bytes] = queue.Queue(maxsize=128)
        self._output_device_index: int | None = None
        self._playback_stop_flag = threading.Event()

        self._vad_model: Any = None
        self._vad_loaded: bool = False
        self._whisper_models: dict[str, Any] = {}
        self._piper_voices: dict[str, Any] = {}
        self._cue_pcm16: dict[str, bytes] = {
            name: _generate_cue_pcm16(name, self.sample_rate) for name in _CUE_PATTERNS
        }

    def _import_sounddevice(self) -> Any:
        if self._sd is not None:
            return self._sd
        try:
            import sounddevice as sd  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "Audio I/O library 'sounddevice' is not installed (install with: pip install -e '.[voice]')"
            ) from exc
        self._sd = sd
        return sd

    def _resolve_device_index(self, device_id: str, *, is_input: bool) -> int | None:
        sd = self._import_sounddevice()
        devices = sd.query_devices()
        channel_key = "max_input_channels" if is_input else "max_output_channels"
        clean = str(device_id or "").strip()

        if clean:
            # Match by explicit numeric index
            if clean.isdigit():
                idx = int(clean)
                if 0 <= idx < len(devices) and int(devices[idx].get(channel_key, 0)) > 0:
                    return idx
            # Match by exact or substring device name
            low = clean.lower()
            for idx, info in enumerate(devices):
                if int(info.get(channel_key, 0)) <= 0:
                    continue
                name = str(info.get("name", ""))
                if name.lower() == low or low in name.lower():
                    return idx
            raise RuntimeError(f"Requested audio device '{clean}' not found")

        # Default device
        default_pair = getattr(sd.default, "device", None)
        default_idx = None
        if isinstance(default_pair, (list, tuple)) and len(default_pair) >= 2:
            candidate = default_pair[0] if is_input else default_pair[1]
            if isinstance(candidate, int) and candidate >= 0:
                default_idx = candidate
        if (
            default_idx is not None
            and default_idx < len(devices)
            and int(devices[default_idx].get(channel_key, 0)) > 0
        ):
            return default_idx

        for idx, info in enumerate(devices):
            if int(info.get(channel_key, 0)) > 0:
                return idx
        kind = "input (microphone)" if is_input else "output (speaker)"
        raise RuntimeError(f"No audio {kind} device detected")

    def _list_audio_devices(self, *, is_input: bool) -> list[AudioDeviceInfo]:
        sd = self._import_sounddevice()
        devices = sd.query_devices()
        channel_key = "max_input_channels" if is_input else "max_output_channels"
        fallback_prefix = "Input" if is_input else "Output"
        default_slot = 0 if is_input else 1
        default_idx = None
        default_pair = getattr(sd.default, "device", None)
        if isinstance(default_pair, (list, tuple)) and len(default_pair) > default_slot:
            default_idx = default_pair[default_slot]
        result: list[AudioDeviceInfo] = []
        for idx, info in enumerate(devices):
            if int(info.get(channel_key, 0)) > 0:
                result.append(
                    AudioDeviceInfo(
                        id=str(idx),
                        name=str(info.get("name", f"{fallback_prefix} {idx}")),
                        is_default=(idx == default_idx),
                    )
                )
        return result

    def list_input_devices(self) -> list[AudioDeviceInfo]:
        return self._list_audio_devices(is_input=True)

    def list_output_devices(self) -> list[AudioDeviceInfo]:
        return self._list_audio_devices(is_input=False)

    def open_input(self, device_id: str = "") -> None:
        self._close_input()
        sd = self._import_sounddevice()
        idx = self._resolve_device_index(device_id, is_input=True)

        def _callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            _ = (frames, time_info, status)
            raw = bytes(indata)
            try:
                self._input_queue.put_nowait(raw)
            except queue.Full:
                try:
                    self._input_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._input_queue.put_nowait(raw)
                except queue.Full:
                    pass

        stream = sd.RawInputStream(
            samplerate=self.sample_rate,
            blocksize=self.frame_samples,
            device=idx,
            channels=1,
            dtype="int16",
            callback=_callback,
        )
        stream.start()
        self._input_stream = stream

    def open_output(self, device_id: str = "") -> None:
        self._output_device_index = self._resolve_device_index(device_id, is_input=False)

    def _close_input(self) -> None:
        if self._input_stream is not None:
            try:
                self._input_stream.stop()
                self._input_stream.close()
            except Exception:  # noqa: BLE001
                pass
            self._input_stream = None
        while not self._input_queue.empty():
            try:
                self._input_queue.get_nowait()
            except queue.Empty:
                break

    def close(self) -> None:
        self.stop_playback()
        self._close_input()

    async def read_mic_frame(self, timeout_seconds: float = 0.05) -> AudioFrame | None:
        if self._input_stream is None:
            return None

        def _get() -> bytes | None:
            try:
                return self._input_queue.get(timeout=max(0.005, float(timeout_seconds)))
            except queue.Empty:
                return None

        raw = await asyncio.to_thread(_get)
        if raw is None:
            return None
        return AudioFrame(pcm16=raw, sample_rate=self.sample_rate)

    def _ensure_vad_loaded(self) -> Any:
        if self._vad_loaded:
            return self._vad_model
        self._vad_loaded = True
        try:
            from silero_vad import load_silero_vad  # type: ignore[import-not-found]

            self._vad_model = load_silero_vad(onnx=True)
        except Exception as exc:  # noqa: BLE001
            logger.info("Silero VAD unavailable (%s); falling back to RMS energy VAD.", exc)
            self._vad_model = None
        return self._vad_model

    def speech_probability(self, frame: AudioFrame) -> float:
        if frame.vad_hint is not None:
            return float(frame.vad_hint)
        model = self._ensure_vad_loaded()
        if model is None:
            return _rms_energy_probability(frame.pcm16)
        try:
            import numpy as np

            samples = np.frombuffer(frame.pcm16, dtype=np.int16).astype(np.float32) / 32768.0
            prob = model(samples, frame.sample_rate)
            return float(prob.item() if hasattr(prob, "item") else prob)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Silero VAD inference fallback: %s", exc)
            return _rms_energy_probability(frame.pcm16)

    def _get_whisper_model(self, model_size: str) -> Any:
        clean_size = "tiny" if str(model_size).strip().lower() == "tiny" else "base"
        cached = self._whisper_models.get(clean_size)
        if cached is not None:
            return cached
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "STT library 'faster-whisper' is not installed (install with: pip install -e '.[voice]')"
            ) from exc

        self.whisper_cache_dir.mkdir(parents=True, exist_ok=True)
        model = WhisperModel(
            clean_size,
            device="cpu",
            compute_type="int8",
            cpu_threads=self.cpu_threads,
            download_root=str(self.whisper_cache_dir),
        )
        self._whisper_models[clean_size] = model
        self.active_stt_engine = f"faster-whisper:{clean_size}(int8,t={self.cpu_threads})"
        return model

    async def transcribe(
        self,
        pcm16: bytes,
        sample_rate: int,
        *,
        language: str = "vi",
        model: str = "base",
    ) -> str:
        if not pcm16:
            return ""

        def _run_stt() -> str:
            import numpy as np

            whisper = self._get_whisper_model(model)
            audio_f32 = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
            lang_arg = None if language in ("", "auto") else language
            segments, _info = whisper.transcribe(
                audio_f32,
                language=lang_arg,
                beam_size=1,
                vad_filter=False,
                without_timestamps=True,
            )
            return " ".join(str(seg.text or "").strip() for seg in segments).strip()

        return await asyncio.to_thread(_run_stt)

    def _resolve_piper_model_path(self, voice: str) -> Path:
        clean_voice = str(voice or "").strip()
        base_dir = self.piper_models_dir.resolve()
        if clean_voice:
            if (
                ".." in clean_voice
                or any(ch in clean_voice for ch in ("/", "\\", ":", "\x00"))
                or Path(clean_voice).is_absolute()
            ):
                raise ValueError(
                    f"Invalid Piper voice '{clean_voice}': path traversal and path separators are forbidden"
                )
            filename = clean_voice if clean_voice.endswith(".onnx") else f"{clean_voice}.onnx"
            candidate = (base_dir / filename).resolve()
            if not candidate.is_relative_to(base_dir):
                raise ValueError(
                    f"Invalid Piper voice '{clean_voice}': resolved path escapes piper_models_dir"
                )
            if candidate.is_file():
                return candidate
        if base_dir.is_dir():
            for onnx_file in sorted(base_dir.glob("*.onnx")):
                resolved = onnx_file.resolve()
                if resolved.is_relative_to(base_dir) and resolved.is_file():
                    return resolved
        raise RuntimeError(
            f"Piper voice model '{clean_voice or 'default'}' not found in {self.piper_models_dir}"
        )

    def _synthesize_piper_sync(self, text: str, voice: str) -> SynthesizedAudio:
        try:
            try:
                from piper_tts.voice import PiperVoice  # type: ignore[import-not-found]
            except ImportError:
                from piper.voice import PiperVoice  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "Offline TTS library 'piper-tts' is not installed (install with: pip install -e '.[voice]')"
            ) from exc

        model_path = self._resolve_piper_model_path(voice)
        key = str(model_path.resolve())
        piper_voice = self._piper_voices.get(key)
        if piper_voice is None:
            piper_voice = PiperVoice.load(str(model_path))
            self._piper_voices[key] = piper_voice

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav_file:
            if hasattr(piper_voice, "synthesize_wav"):
                piper_voice.synthesize_wav(text, wav_file)
            else:
                piper_voice.synthesize(text, wav_file)
        buf.seek(0)
        with wave.open(buf, "rb") as wav_in:
            sr = wav_in.getframerate()
            pcm16 = wav_in.readframes(wav_in.getnframes())
        self.active_tts_engine = f"piper:{model_path.stem}"
        return SynthesizedAudio(pcm16=pcm16, sample_rate=sr, engine="piper", text=text)

    async def _synthesize_edge_tts(self, text: str, voice: str, language: str) -> SynthesizedAudio:
        try:
            import edge_tts  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "Optional TTS library 'edge-tts' is not installed (install with: pip install -e '.[voice]')"
            ) from exc

        resolved_voice = voice.strip() or (
            "en-US-JennyNeural" if language == "en" else "vi-VN-HoaiMyNeural"
        )
        communicate = edge_tts.Communicate(text, voice=resolved_voice)
        mp3_chunks = bytearray()
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                mp3_chunks.extend(chunk["data"])
        if not mp3_chunks:
            raise RuntimeError("edge-tts returned empty audio stream")

        # Decode MP3 bytes to PCM16 via PyAV (already bundled with faster-whisper)
        def _decode_mp3(raw_mp3: bytes) -> tuple[bytes, int]:
            import av  # type: ignore[import-not-found]

            container = av.open(io.BytesIO(raw_mp3))
            resampler = av.AudioResampler(format="s16", layout="mono", rate=24000)
            out = bytearray()
            for frame in container.decode(audio=0):
                for resampled in resampler.resample(frame):
                    out.extend(bytes(resampled.planes[0]))
            return bytes(out), 24000

        pcm16, sr = await asyncio.to_thread(_decode_mp3, bytes(mp3_chunks))
        self.active_tts_engine = f"edge_tts:{resolved_voice}"
        return SynthesizedAudio(pcm16=pcm16, sample_rate=sr, engine="edge_tts", text=text)

    async def synthesize(
        self,
        text: str,
        *,
        engine: str = "piper",
        voice: str = "",
        language: str = "vi",
    ) -> SynthesizedAudio:
        clean_engine = str(engine or "piper").strip().lower()
        if clean_engine == "edge_tts":
            return await self._synthesize_edge_tts(text, voice, language)
        return await asyncio.to_thread(self._synthesize_piper_sync, text, voice)

    def _play_pcm16_sync(
        self,
        pcm16: bytes,
        sample_rate: int,
        *,
        cancel_event: asyncio.Event | None,
        output_device: str,
    ) -> bool:
        sd = self._import_sounddevice()
        idx = self._output_device_index
        if output_device.strip():
            idx = self._resolve_device_index(output_device, is_input=False)
        self._playback_stop_flag.clear()
        chunk_bytes = max(2, int(sample_rate * 0.04) * 2)  # ~40ms slices for crisp barge-in stop
        with sd.RawOutputStream(
            samplerate=sample_rate,
            channels=1,
            dtype="int16",
            device=idx,
        ) as stream:
            for offset in range(0, len(pcm16), chunk_bytes):
                if self._playback_stop_flag.is_set() or (
                    cancel_event is not None and cancel_event.is_set()
                ):
                    return False
                stream.write(pcm16[offset : offset + chunk_bytes])
        return True

    async def play_cue(self, cue_name: str, *, output_device: str = "") -> None:
        key = str(cue_name or "").strip().lower()
        pcm = self._cue_pcm16.get(key, self._cue_pcm16["wake"])
        await asyncio.to_thread(
            self._play_pcm16_sync,
            pcm,
            self.sample_rate,
            cancel_event=None,
            output_device=output_device,
        )

    async def play_audio(
        self,
        audio: SynthesizedAudio,
        *,
        cancel_event: asyncio.Event,
        output_device: str = "",
    ) -> bool:
        return await asyncio.to_thread(
            self._play_pcm16_sync,
            audio.pcm16,
            audio.sample_rate,
            cancel_event=cancel_event,
            output_device=output_device,
        )

    def stop_playback(self) -> None:
        self._playback_stop_flag.set()

    def probe_capabilities(self) -> dict[str, Any]:
        """Non-throwing readiness probe for diagnostics and Home Node startup checks."""
        deps: dict[str, bool] = {}
        for mod_name in ("sounddevice", "silero_vad", "faster_whisper", "piper", "edge_tts"):
            try:
                __import__(mod_name)
                deps[mod_name] = True
            except Exception:  # noqa: BLE001
                deps[mod_name] = False

        in_devs: list[dict[str, Any]] = []
        out_devs: list[dict[str, Any]] = []
        audio_error = ""
        try:
            in_devs = [d.to_dict() for d in self.list_input_devices()]
            out_devs = [d.to_dict() for d in self.list_output_devices()]
        except Exception as exc:  # noqa: BLE001
            audio_error = str(exc)

        return {
            "cpu_threads": self.cpu_threads,
            "piper_models_dir": str(self.piper_models_dir),
            "whisper_cache_dir": str(self.whisper_cache_dir),
            "dependencies": deps,
            "input_devices": in_devs,
            "output_devices": out_devs,
            "audio_error": audio_error,
        }

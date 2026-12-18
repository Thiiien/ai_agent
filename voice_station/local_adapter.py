from __future__ import annotations

import asyncio
import io
import logging
import math
import queue
import re
import struct
import threading
import unicodedata
import wave
from pathlib import Path
from typing import Any

from voice_station.port import AudioDeviceInfo, AudioFrame, SynthesizedAudio

logger = logging.getLogger("voice_station.local_adapter")

SAMPLE_RATE = 16000
FRAME_SAMPLES = 512  # 32ms @ 16kHz (Silero VAD native window size)


def _clamp_cpu_threads(raw: int) -> int:
    return max(1, min(int(raw), 8))


def format_stt_engine_label(
    model: str,
    *,
    cpu_threads: int | None = None,
    is_fallback: bool = False,
) -> str:
    clean_model = str(model or "sherpa-vi").strip().lower()
    meta: list[str] = ["int8"]
    if cpu_threads is not None:
        meta.append(f"t={int(cpu_threads)}")
    if is_fallback:
        meta.append("fallback")
    details = ",".join(meta)
    if clean_model == "sherpa-vi":
        return f"sherpa-onnx:zipformer-vi-30M({details})"
    clean_size = clean_model if clean_model in ("small", "base", "tiny") else "base"
    return f"faster-whisper:{clean_size}({details})"


_HALLUCINATION_PREFIXES: tuple[str, ...] = (
    # Vietnamese Whisper YouTube / subtitle boilerplate
    "hay subscribe cho kenh",
    "subscribe cho kenh",
    "dung quen dang ky kenh",
    "hay dang ky kenh",
    "dang ky kenh",
    "dung quen bam chuong",
    "dung quen nhan chuong",
    "hay bam chuong thong bao",
    "hay nhan chuong thong bao",
    "bam chuong thong bao",
    "nhan chuong thong bao",
    "cam on cac ban da theo doi",
    "cam on ban da theo doi",
    "xin cam on cac ban da theo doi",
    "cam on cac ban da xem",
    "xin cam on cac ban da xem",
    "cam on da xem video",
    "hen gap lai cac ban o video",
    "phu de boi",
    # English Whisper YouTube / subtitle boilerplate
    "thank you for watching",
    "thanks for watching",
    "please subscribe",
    "please like and subscribe",
    "subscribe to my channel",
    "like and subscribe",
    "subtitles by",
    "transcribed by",
    "captioned by",
)

_HALLUCINATION_EXACT: frozenset[str] = frozenset(
    {
        "subscribe",
        "amara org",
        "ghien mi go",
        "la la school",
    }
)


def _normalize_hallucination_key(text: str) -> str:
    lowered = str(text or "").strip().lower().replace("đ", "d")
    decomposed = unicodedata.normalize("NFKD", lowered)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9\s]+", " ", ascii_only)
    return " ".join(cleaned.split())


def _clean_stt_transcript(text: str) -> str:
    """Strip special decoder tokens (e.g. <unk>, <) and discard punctuation-only noise."""
    cleaned = re.sub(r"<[^>]*>|[<>]", " ", str(text or ""))
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned or not any(ch.isalnum() for ch in cleaned):
        return ""
    return cleaned


def filter_stt_hallucination(text: str) -> str:
    """Discard common Whisper YouTube/subtitle hallucination boilerplate without touching real commands."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    norm = _normalize_hallucination_key(raw)
    if not norm:
        return ""
    if norm in _HALLUCINATION_EXACT:
        return ""
    if any(norm.startswith(prefix) for prefix in _HALLUCINATION_PREFIXES):
        return ""
    return raw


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
    """Lightweight fallback VAD probability if ONNX Silero VAD is unavailable."""
    n = len(pcm16) // 2
    if n <= 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", pcm16[: n * 2])
    mean_sq = sum(s * s for s in samples) / n
    rms = math.sqrt(mean_sq) / 32768.0
    # Smoothly map typical speech RMS (~0.02-0.15) into 0.0..1.0
    return min(1.0, max(0.0, rms * 12.0))


def _resolve_tensor_shape(raw_shape: Any, default: tuple[int, ...]) -> tuple[int, ...]:
    if not isinstance(raw_shape, (list, tuple)) or len(raw_shape) != len(default):
        return default
    return tuple(
        int(dim) if isinstance(dim, int) and not isinstance(dim, bool) and dim > 0 else fallback
        for dim, fallback in zip(raw_shape, default)
    )


class _OnnxSileroVad:
    """PyTorch-free streaming Silero VAD running directly on onnxruntime.

    Supports all three Silero ONNX schemas by inspecting model input names and shapes:
    - v5 (`input`, `state`, `sr`): 64-sample context + 512 samples, `state` [2, 1, 128]
    - v4 (`input`, `sr`, `h`, `c`, e.g. k2-fsa/sherpa-onnx): 512 samples, `h`/`c` [2, 1, 64]
    - v6 (`input`, `h`, `c`, bundled with `faster-whisper`): 64-sample context + 512 samples, `h`/`c` [1, 1, 128]
    """

    def __init__(self, model_path: Path) -> None:
        import numpy as np
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        opts.log_severity_level = 4

        self._session = ort.InferenceSession(
            str(model_path),
            providers=["CPUExecutionProvider"],
            sess_options=opts,
        )
        inputs_by_name = {inp.name: inp for inp in self._session.get_inputs()}
        input_names = set(inputs_by_name)
        self._window_samples = FRAME_SAMPLES
        self._input_name = "x" if "x" in input_names else "input"
        audio_input = inputs_by_name.get(self._input_name)
        raw_audio_shape = getattr(audio_input, "shape", None) if audio_input is not None else None
        fixed_audio_len = (
            int(raw_audio_shape[-1])
            if isinstance(raw_audio_shape, (list, tuple))
            and raw_audio_shape
            and isinstance(raw_audio_shape[-1], int)
            and not isinstance(raw_audio_shape[-1], bool)
            and raw_audio_shape[-1] > 0
            else None
        )

        if "state" in input_names:
            self._schema = "v5"
            self._context_size = 0 if fixed_audio_len == FRAME_SAMPLES else 64
            state_shape = _resolve_tensor_shape(inputs_by_name["state"].shape, (2, 1, 128))
            self._state: Any = np.zeros(state_shape, dtype=np.float32)
            self._h: Any = None
            self._c: Any = None
        elif {"h", "c"}.issubset(input_names) and "sr" in input_names:
            self._schema = "v4"
            self._context_size = 0
            h_shape = _resolve_tensor_shape(inputs_by_name["h"].shape, (2, 1, 64))
            c_shape = _resolve_tensor_shape(inputs_by_name["c"].shape, (2, 1, 64))
            self._h = np.zeros(h_shape, dtype=np.float32)
            self._c = np.zeros(c_shape, dtype=np.float32)
            self._state = None
        elif {"h", "c"}.issubset(input_names):
            # k2-fsa/sherpa-onnx silero_vad.onnx uses ('x', [1, 512], 'h' [2,1,64], 'c' [2,1,64]) without sr/context;
            # faster-whisper silero_vad_v6.onnx uses ('input', [1, 576], 'h' [1,1,128], 'c' [1,1,128]) with 64-sample context.
            self._schema = "v4_sherpa" if (self._input_name == "x" or fixed_audio_len == FRAME_SAMPLES) else "v6"
            self._context_size = 0 if self._schema == "v4_sherpa" else 64
            default_hc = (2, 1, 64) if self._schema == "v4_sherpa" else (1, 1, 128)
            h_shape = _resolve_tensor_shape(inputs_by_name["h"].shape, default_hc)
            c_shape = _resolve_tensor_shape(inputs_by_name["c"].shape, default_hc)
            self._h = np.zeros(h_shape, dtype=np.float32)
            self._c = np.zeros(c_shape, dtype=np.float32)
            self._state = None
        else:
            raise ValueError(f"Unsupported Silero VAD ONNX input schema: {sorted(input_names)}")

        self._context = np.zeros(self._context_size, dtype=np.float32)

    def __call__(self, samples: Any, sample_rate: int = SAMPLE_RATE) -> float:
        import numpy as np

        arr = np.asarray(samples, dtype=np.float32).reshape(-1)
        if arr.size < self._window_samples:
            arr = np.pad(arr, (0, self._window_samples - arr.size))
        elif arr.size > self._window_samples:
            arr = arr[: self._window_samples]

        if self._context_size > 0:
            window = np.concatenate([self._context, arr]).reshape(1, -1).astype(np.float32, copy=False)
            self._context = arr[-self._context_size :].copy()
        else:
            window = arr.reshape(1, -1).astype(np.float32, copy=False)

        if self._schema == "v5":
            out, self._state = self._session.run(
                None,
                {
                    self._input_name: window,
                    "state": self._state,
                    "sr": np.array(int(sample_rate), dtype=np.int64),
                },
            )
        elif self._schema == "v4":
            out, self._h, self._c = self._session.run(
                None,
                {
                    self._input_name: window,
                    "sr": np.array(int(sample_rate), dtype=np.int64),
                    "h": self._h,
                    "c": self._c,
                },
            )
        else:
            out, self._h, self._c = self._session.run(
                None,
                {self._input_name: window, "h": self._h, "c": self._c},
            )
        prob = float(np.asarray(out).reshape(-1)[0])
        return min(1.0, max(0.0, prob))


class LocalAudioSpeechAdapter:
    """Cross-platform (Windows & Linux) local hardware/ML adapter behind AudioSpeechPort.

    All optional heavy/hardware libraries (sounddevice, onnxruntime, sherpa_onnx,
    faster_whisper, piper, edge_tts) are imported lazily so the worker can run, report
    degraded status, and be tested cleanly even when optional voice dependencies or
    audio hardware are absent.
    """

    def __init__(
        self,
        *,
        cpu_threads: int = 4,
        piper_models_dir: Path | str = "./data/voice_models/piper",
        whisper_cache_dir: Path | str = "./data/voice_models/whisper",
        sherpa_models_dir: Path | str = "./data/voice_models/sherpa",
        sample_rate: int = SAMPLE_RATE,
        frame_samples: int = FRAME_SAMPLES,
    ) -> None:
        self.cpu_threads = _clamp_cpu_threads(cpu_threads)
        self.piper_models_dir = Path(piper_models_dir)
        self.whisper_cache_dir = Path(whisper_cache_dir)
        self.sherpa_models_dir = Path(sherpa_models_dir)
        self.sample_rate = sample_rate
        self.frame_samples = frame_samples

        self.active_stt_engine: str = ""
        self.active_tts_engine: str = "piper"

        self._sd: Any = None
        self._input_stream: Any = None
        self._input_queue: queue.Queue[bytes] = queue.Queue(maxsize=128)
        self._output_device_index: int | None = None
        self._playback_stop_flag = threading.Event()

        self._vad_model: Any = None
        self._vad_loaded: bool = False
        self._vad_backend: str = "unloaded"
        self._vad_error_logged: bool = False
        self._sherpa_recognizer: Any = None
        self._sherpa_fallback_reason: str = ""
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

    def drain_input(self) -> int:
        """Discard stale buffered mic frames accumulated while STT/TTS/cue ran."""
        dropped = 0
        while True:
            try:
                self._input_queue.get_nowait()
                dropped += 1
            except queue.Empty:
                break
        return dropped

    def _close_input(self) -> None:
        if self._input_stream is not None:
            try:
                self._input_stream.stop()
                self._input_stream.close()
            except Exception:  # noqa: BLE001
                pass
            self._input_stream = None
        self.drain_input()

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

    def _resolve_onnx_vad_model_path(self) -> Path | None:
        base_dir = self.sherpa_models_dir.resolve()
        if base_dir.is_dir():
            direct = (base_dir / "silero_vad.onnx").resolve()
            if direct.is_relative_to(base_dir) and direct.is_file():
                return direct
            for child in sorted(base_dir.iterdir()):
                if not child.is_dir():
                    continue
                candidate = (child / "silero_vad.onnx").resolve()
                if candidate.is_relative_to(base_dir) and candidate.is_file():
                    return candidate
        try:
            from faster_whisper.utils import get_assets_path  # type: ignore[import-not-found]

            bundled = Path(get_assets_path()) / "silero_vad_v6.onnx"
            if bundled.is_file():
                return bundled
        except Exception:  # noqa: BLE001
            pass
        return None

    def _ensure_vad_loaded(self) -> Any:
        if self._vad_loaded:
            return self._vad_model
        self._vad_loaded = True

        vad_path = self._resolve_onnx_vad_model_path()
        if vad_path is not None:
            try:
                self._vad_model = _OnnxSileroVad(vad_path)
                self._vad_backend = "onnx_silero"
                logger.info("Loaded PyTorch-free ONNX Silero VAD from %s", vad_path.name)
                return self._vad_model
            except Exception as exc:  # noqa: BLE001
                logger.info("ONNX Silero VAD init failed (%s); falling back to RMS energy VAD.", exc)
        else:
            logger.info("ONNX Silero VAD model not found; falling back to RMS energy VAD.")

        self._vad_model = None
        self._vad_backend = "rms"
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
            if not self._vad_error_logged:
                self._vad_error_logged = True
                logger.warning("ONNX Silero VAD inference failed (%s); falling back to RMS energy VAD.", exc)
            return _rms_energy_probability(frame.pcm16)

    @staticmethod
    def _pick_transducer_onnx(directory: Path, base_dir: Path, role: str) -> Path | None:
        candidates: list[Path] = []
        for pattern in (f"*{role}*int8*.onnx", f"{role}*.onnx", f"*{role}*.onnx"):
            for path in sorted(directory.glob(pattern)):
                resolved = path.resolve()
                if resolved.is_relative_to(base_dir) and resolved.is_file():
                    candidates.append(resolved)
            if candidates:
                return candidates[0]
        return None

    def _resolve_sherpa_vi_files(self) -> dict[str, Path] | None:
        base_dir = self.sherpa_models_dir.resolve()
        if not base_dir.is_dir():
            return None

        search_dirs: list[Path] = [base_dir]
        for child in sorted(base_dir.iterdir()):
            if child.is_dir():
                resolved_child = child.resolve()
                if resolved_child.is_relative_to(base_dir):
                    search_dirs.append(resolved_child)

        for candidate_dir in search_dirs:
            tokens = (candidate_dir / "tokens.txt").resolve()
            if not (tokens.is_relative_to(base_dir) and tokens.is_file()):
                continue
            encoder = self._pick_transducer_onnx(candidate_dir, base_dir, "encoder")
            decoder = self._pick_transducer_onnx(candidate_dir, base_dir, "decoder")
            joiner = self._pick_transducer_onnx(candidate_dir, base_dir, "joiner")
            if encoder and decoder and joiner:
                return {
                    "encoder": encoder,
                    "decoder": decoder,
                    "joiner": joiner,
                    "tokens": tokens,
                }
        return None

    def _get_sherpa_recognizer(self) -> tuple[Any | None, str]:
        if self._sherpa_recognizer is not None:
            return self._sherpa_recognizer, ""
        try:
            import sherpa_onnx  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            return None, f"sherpa-onnx is not installed ({exc})"

        files = self._resolve_sherpa_vi_files()
        if files is None:
            return (
                None,
                f"Sherpa-ONNX Zipformer-vi model files (encoder/decoder/joiner/tokens.txt) not found in {self.sherpa_models_dir}",
            )

        try:
            recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
                tokens=str(files["tokens"]),
                encoder=str(files["encoder"]),
                decoder=str(files["decoder"]),
                joiner=str(files["joiner"]),
                num_threads=self.cpu_threads,
                sample_rate=self.sample_rate,
                feature_dim=80,
                decoding_method="greedy_search",
                provider="cpu",
            )
        except Exception as exc:  # noqa: BLE001
            return None, f"Failed to initialize Sherpa-ONNX Zipformer-vi recognizer: {exc}"

        self._sherpa_recognizer = recognizer
        self.active_stt_engine = format_stt_engine_label("sherpa-vi", cpu_threads=self.cpu_threads)
        return recognizer, ""

    def _get_whisper_model(self, model_size: str, *, is_fallback: bool = False) -> Any:
        raw_size = str(model_size or "").strip().lower()
        clean_size = raw_size if raw_size in ("small", "base", "tiny") else "base"
        cached = self._whisper_models.get(clean_size)
        if cached is not None:
            self.active_stt_engine = format_stt_engine_label(
                clean_size, cpu_threads=self.cpu_threads, is_fallback=is_fallback
            )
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
        self.active_stt_engine = format_stt_engine_label(
            clean_size, cpu_threads=self.cpu_threads, is_fallback=is_fallback
        )
        return model

    async def transcribe(
        self,
        pcm16: bytes,
        sample_rate: int,
        *,
        language: str = "vi",
        model: str = "sherpa-vi",
        initial_prompt: str = "",
    ) -> str:
        if not pcm16:
            return ""

        def _run_stt() -> str:
            import numpy as np

            audio_f32 = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
            clean_model = str(model or "sherpa-vi").strip().lower()
            is_fallback = False

            if clean_model == "sherpa-vi":
                recognizer, reason = self._get_sherpa_recognizer()
                if recognizer is not None:
                    stream = recognizer.create_stream()
                    stream.accept_waveform(int(sample_rate), audio_f32)
                    recognizer.decode_stream(stream)
                    self.active_stt_engine = format_stt_engine_label(
                        "sherpa-vi", cpu_threads=self.cpu_threads
                    )
                    return _clean_stt_transcript(str(getattr(stream.result, "text", "") or ""))
                if reason != self._sherpa_fallback_reason:
                    self._sherpa_fallback_reason = reason
                    logger.warning(
                        "Sherpa-ONNX Vietnamese STT unavailable (%s); falling back to faster-whisper:base.",
                        reason,
                    )
                is_fallback = True
                clean_model = "base"

            whisper = self._get_whisper_model(clean_model, is_fallback=is_fallback)
            lang_arg = None if language in ("", "auto") else language
            prompt_arg = str(initial_prompt or "").strip() or None
            segments, _info = whisper.transcribe(
                audio_f32,
                language=lang_arg,
                beam_size=1,
                vad_filter=True,
                condition_on_previous_text=False,
                initial_prompt=prompt_arg,
                without_timestamps=True,
            )
            raw_text = " ".join(str(seg.text or "").strip() for seg in segments).strip()
            return filter_stt_hallucination(_clean_stt_transcript(raw_text))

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
        for mod_name in (
            "sounddevice",
            "onnxruntime",
            "sherpa_onnx",
            "faster_whisper",
            "edge_tts",
        ):
            try:
                __import__(mod_name)
                deps[mod_name] = True
            except Exception:  # noqa: BLE001
                deps[mod_name] = False
        try:
            __import__("piper_tts")
            deps["piper"] = True
        except Exception:  # noqa: BLE001
            try:
                __import__("piper")
                deps["piper"] = True
            except Exception:  # noqa: BLE001
                deps["piper"] = False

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
            "sherpa_models_dir": str(self.sherpa_models_dir),
            "sherpa_vi_model_ready": self._resolve_sherpa_vi_files() is not None,
            "onnx_vad_ready": bool(
                deps["onnxruntime"] and self._resolve_onnx_vad_model_path() is not None
            ),
            "dependencies": deps,
            "input_devices": in_devs,
            "output_devices": out_devs,
            "audio_error": audio_error,
        }

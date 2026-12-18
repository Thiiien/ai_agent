from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
from collections.abc import Sequence
from typing import Any

from voice_station.client import VoiceStationCoreClient
from voice_station.local_adapter import LocalAudioSpeechAdapter
from voice_station.worker import VoiceStationWorker, WorkerOptions


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m voice_station",
        description="Run the standalone cross-platform Aegis local Voice Station worker.",
    )
    parser.add_argument(
        "--core-url",
        default=(
            os.environ.get("VOICE_STATION_CORE_URL")
            or os.environ.get("AEGIS_CORE_URL")
            or "http://127.0.0.1:8001"
        ),
        help="Assistant Core base URL (env: VOICE_STATION_CORE_URL or AEGIS_CORE_URL).",
    )
    parser.add_argument(
        "--token",
        default=(
            os.environ.get("VOICE_STATION_TOKEN")
            or os.environ.get("OWNER_ACCESS_TOKEN")
            or ""
        ),
        help="Voice Station or Owner auth token (env: VOICE_STATION_TOKEN or OWNER_ACCESS_TOKEN).",
    )
    parser.add_argument(
        "--station-id",
        default=os.environ.get("VOICE_STATION_ID", "living_room"),
        help="Unique Voice Station identifier (env: VOICE_STATION_ID).",
    )
    parser.add_argument(
        "--room-area",
        default=os.environ.get("VOICE_STATION_ROOM_AREA", "Phòng khách"),
        help="Human-readable room area label (env: VOICE_STATION_ROOM_AREA).",
    )
    parser.add_argument(
        "--cpu-threads",
        type=int,
        default=_env_int("VOICE_STATION_CPU_THREADS", 4),
        help="Bounded CPU threads for local STT (1..8, default 4, env: VOICE_STATION_CPU_THREADS).",
    )
    parser.add_argument(
        "--piper-models-dir",
        default=os.environ.get("VOICE_STATION_PIPER_MODELS_DIR", "./data/voice_models/piper"),
        help="Directory holding offline Piper ONNX voice models (env: VOICE_STATION_PIPER_MODELS_DIR).",
    )
    parser.add_argument(
        "--whisper-cache-dir",
        default=os.environ.get("VOICE_STATION_WHISPER_CACHE_DIR", "./data/voice_models/whisper"),
        help="Directory caching local faster-whisper int8 models (env: VOICE_STATION_WHISPER_CACHE_DIR).",
    )
    parser.add_argument(
        "--sherpa-models-dir",
        default=os.environ.get("VOICE_STATION_SHERPA_MODELS_DIR", "./data/voice_models/sherpa"),
        help="Directory holding offline Sherpa-ONNX Zipformer-vi and Silero VAD ONNX models (env: VOICE_STATION_SHERPA_MODELS_DIR).",
    )
    parser.add_argument(
        "--heartbeat-interval",
        type=float,
        default=_env_float("VOICE_STATION_HEARTBEAT_INTERVAL", 15.0),
        help="Seconds between heartbeats to Assistant Core (env: VOICE_STATION_HEARTBEAT_INTERVAL).",
    )
    parser.add_argument(
        "--playback-poll-interval",
        type=float,
        default=_env_float("VOICE_STATION_PLAYBACK_POLL_INTERVAL", 1.0),
        help="Seconds between playback queue polls (env: VOICE_STATION_PLAYBACK_POLL_INTERVAL).",
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("VOICE_STATION_LOG_LEVEL", "INFO"),
        help="Python log level (DEBUG, INFO, WARNING, ERROR).",
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Validate configuration, probe local audio/voice capabilities, print JSON, and exit.",
    )
    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="List detected local audio input/output devices as JSON and exit.",
    )
    return parser


async def _run_worker(args: argparse.Namespace, adapter: LocalAudioSpeechAdapter) -> int:
    client = VoiceStationCoreClient(
        base_url=args.core_url,
        token=args.token,
    )
    worker = VoiceStationWorker(
        port=adapter,
        client=client,
        options=WorkerOptions(
            station_id=args.station_id,
            room_area=args.room_area,
            heartbeat_interval_seconds=max(1.0, float(args.heartbeat_interval)),
            playback_poll_interval_seconds=max(0.2, float(args.playback_poll_interval)),
        ),
    )

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, worker.request_stop)
        except (NotImplementedError, RuntimeError):
            # Windows ProactorEventLoop does not support add_signal_handler; KeyboardInterrupt handles SIGINT.
            pass

    try:
        await worker.run_forever()
    except KeyboardInterrupt:
        worker.request_stop()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    # Suppress repetitive 1-second HTTP playback poll INFO logs from httpx/httpcore
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    core_url = str(args.core_url or "").strip()
    if not core_url.startswith(("http://", "https://")):
        print(f"Error: --core-url must start with http:// or https:// (got '{core_url}')", file=sys.stderr)
        return 2

    station_id = str(args.station_id or "").strip()
    if not station_id:
        print("Error: --station-id must not be empty", file=sys.stderr)
        return 2

    adapter = LocalAudioSpeechAdapter(
        cpu_threads=args.cpu_threads,
        piper_models_dir=args.piper_models_dir,
        whisper_cache_dir=args.whisper_cache_dir,
        sherpa_models_dir=args.sherpa_models_dir,
    )

    if args.list_devices:
        probe = adapter.probe_capabilities()
        print(
            json.dumps(
                {
                    "input_devices": probe["input_devices"],
                    "output_devices": probe["output_devices"],
                    "audio_error": probe["audio_error"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.check_config:
        summary: dict[str, Any] = {
            "status": "ok",
            "core_url": core_url.rstrip("/"),
            "station_id": station_id,
            "room_area": str(args.room_area or ""),
            "token_configured": bool(str(args.token or "").strip()),
            "heartbeat_interval": max(1.0, float(args.heartbeat_interval)),
            "playback_poll_interval": max(0.2, float(args.playback_poll_interval)),
            "capabilities": adapter.probe_capabilities(),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    return asyncio.run(_run_worker(args, adapter))


if __name__ == "__main__":
    raise SystemExit(main())

# 04: Cross-platform local Voice Station worker (Silero VAD, custom wake-name STT, offline Piper/optional edge-tts, and barge-in)

**What to build:** Deliver the standalone, cross-platform local **Voice Station** worker that runs natively on Windows today and Linux in production, using low-CPU local Silero VAD and CPU-bounded `faster-whisper` (`int8`) to detect any custom Vietnamese or English wake name configured in the **Owner Console**, calling **Assistant Core** in **Shared Room** scope, speaking replies via 100% offline **Piper TTS** (or optional `edge-tts`), suppressing self-echo during playback, supporting barge-in interruption, and playing queued **Proactive Announcement** messages politely without interrupting active conversations.

**Blocked by:** 01: Voice Station settings, Shared Room execution scope, and playback queue on Assistant Core

**Status:** resolved

- [x] The **Voice Station** worker isolates microphone capture, audio playback, VAD, STT, and TTS behind a single clean Audio/Speech port seam so the full state machine is testable deterministically without physical audio hardware, ML model downloads, or live network calls.
- [x] During quiet room periods, only low-CPU Silero VAD runs; non-speech noise and spoken utterances that do not match the live `wake_name` or `wake_aliases` (with normalized Vietnamese/English fuzzy matching) are discarded locally without calling **Assistant Core**.
- [x] The worker hot-refreshes configuration from **Assistant Core** (so wake-name, alias, mute, device, or TTS engine edits made in the **Owner Console** apply without restarting the worker) and periodically reports live station status plus enumerated local audio input/output devices.
- [x] When the wake name is detected, the worker plays a brief acoustic cue, captures the full command until VAD end-of-speech (supporting both single-utterance `"<wake_name> <command>"` and wake-then-speak flow), sends the transcript to **Assistant Core**, and speaks the returned reply using offline **Piper TTS** by default (or `edge-tts` when explicitly enabled by the **Owner**), bounding CPU threads cleanly for CPU-only hardware.
- [x] Playback prevents self-triggering feedback loops via echo suppression/microphone gating and supports barge-in (stopping active speech immediately when a valid wake-name interruption is detected and starting the new command turn).
- [x] The worker polls/receives queued **Proactive Announcement** items for its `station_id`, yields politely while a voice conversation turn is active, drops announcements whose TTL expired while busy, and speaks valid announcements aloud.
- [x] If no microphone or speaker is attached (or audio device initialization fails), the worker degrades gracefully, reports audio-unavailable health status to **Assistant Core**, and stays alive without crashing the **Home Node**.
- [x] Automated integration tests at Seam 2 (using fake Audio/Speech port doubles) verify silence/VAD gating, non-wake speech rejection, live custom Vietnamese/English wake-name hot reload, echo suppression, barge-in cancellation, queued **Proactive Announcement** yielding and TTL expiry, and missing-hardware graceful degradation.

## Comments

- Resolved on `feat/aegis-home-node-voice-station` in commits `414f1f1` and `3535d35`. Verified with full offline pytest suite (`198 passed`).

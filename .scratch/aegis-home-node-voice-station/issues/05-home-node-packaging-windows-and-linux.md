# 05: Unified Home Node packaging (Windows test launcher and Linux appliance production blueprint)

**What to build:** Package all four **Home Node** services (**Home Assistant**, Home Assistant **Device Bridge**, **Assistant Core**, and the local **Voice Station** worker) into a single cohesive operating experience: an updated Windows launcher script and setup guide for immediate testing on the current Windows PC, plus a production-ready Linux appliance deployment blueprint (Docker Compose + systemd service definitions with host networking and audio passthrough) verified by configuration and startup contract tests.

**Blocked by:** 02: Deterministic Proactive Announcement engine over Home Assistant Bridge events; 03: Owner Console management UI for Home Node, Voice Station, and Proactive Announcements; 04: Cross-platform local Voice Station worker (Silero VAD, custom wake-name STT, offline Piper/optional edge-tts, and barge-in)

**Status:** resolved

- [x] The Windows local runner starts, health-checks, and cleanly stops all four **Home Node** services in dependency order (**Home Assistant** → Home Assistant **Device Bridge** → **Assistant Core** → **Voice Station**), supports a flag to skip or run headless without audio hardware, and surfaces clear status output for each component.
- [x] A dedicated Windows & Home Node setup guide documents installing optional local voice dependencies (Silero VAD, `faster-whisper`, Piper Vietnamese voice model), choosing microphone/speaker devices in the **Owner Console**, CPU tuning tips for CPU-only PCs, and acoustic echo cancellation (AEC) speakerphone recommendations for seamless barge-in.
- [x] A production Linux appliance deployment bundle provides validated Docker Compose configuration and systemd unit templates for auto-start and crash/power-loss recovery on Ubuntu/Debian hardware, including host-network configuration for Home Assistant mDNS/Bluetooth discovery and audio device passthrough for the local **Voice Station**.
- [x] Automated tests at Seam 3 validate the Linux appliance Compose/systemd configuration syntax and wiring, Windows launcher dry-run/configuration checks, and graceful startup when audio hardware is absent.

## Comments

- Resolved on `feat/aegis-home-node-voice-station` in commits `a679e38` and `3535d35`. Verified with `docker compose config -q` (base & audio overlay), PowerShell 5.1 syntax/dry-run check, and full offline pytest suite (`198 passed`).

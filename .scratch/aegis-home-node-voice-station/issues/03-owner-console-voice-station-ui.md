# 03: Owner Console management UI for Home Node, Voice Station, and Proactive Announcements

**What to build:** Add a dedicated **Home Node & Voice Station** management panel to the **Owner Console** so the **Owner** can inspect live **Voice Station** status, configure a custom Vietnamese or English wake name and phonetic aliases with immediate effect, choose microphone/speaker devices and TTS engine (`Piper` offline vs optional `edge-tts`), toggle microphone privacy mute, manage **Proactive Announcement** Quiet Hours, cooldown, arrival sensors, `person.*` user mappings, and `allow_spoken_briefing_on_arrival`, and run one-click voice and arrival announcement tests.

**Blocked by:** 01: Voice Station settings, Shared Room execution scope, and playback queue on Assistant Core; 02: Deterministic Proactive Announcement engine over Home Assistant Bridge events

**Status:** resolved

- [x] The **Owner Console** displays live **Voice Station** status (online/offline, `station_id`/`room_area`, listening/muted state, microphone/speaker availability, active wake name, and active STT/TTS engine).
- [x] The **Owner** can edit and save the free-form `wake_name`, `wake_aliases`, language, microphone/speaker device selection (populated from devices reported by the station), privacy mute toggle (`enabled`), VAD threshold, `barge_in_enabled`, and TTS engine (`piper` default offline vs optional `edge_tts` with clear online-TTS privacy note), with validation feedback and immediate hot-reload on the **Voice Station**.
- [x] The **Owner** can configure **Proactive Announcement** rules: enable toggle, Quiet Hours start/end, cooldown duration, selectable arrival trigger **Connected Device** list, `person.*` to **User** mappings, and per-**User** `allow_spoken_briefing_on_arrival` toggle (defaulting to off).
- [x] The **Owner Console** provides one-click **Test Voice (`test-speak`)** and **Test Arrival Announcement (`test-announcement`)** actions that show immediate feedback (generated spoken text, privacy scope, and enqueue/delivery status).
- [x] Automated UI/API contract tests verify that **Owner Console** renders and submits all **Voice Station** and **Proactive Announcement** fields cleanly and that non-**Owner** callers cannot access the underlying management endpoints.

## Comments

- Resolved on `feat/aegis-home-node-voice-station` in commits `c4b6682` and `3535d35`. Verified with `node --check ui/app.js` and full offline pytest suite (`198 passed`).

# 02: Deterministic Proactive Announcement engine over Home Assistant Bridge events

**What to build:** Connect **Home Assistant** arrival and presence sensor transitions (door sensors, motion/mmWave sensors, and `person.*` trackers) through the existing **Device Bridge** event webhook into a deterministic **Proactive Announcement** engine on **Assistant Core** that enforces arrival transitions, anti-spam cooldown, Quiet Hours, and strict **Shared Room** vs opt-in personal **Home Briefing** privacy before synthesizing and enqueuing spoken greetings for the **Voice Station**.

**Blocked by:** 01: Voice Station settings, Shared Room execution scope, and playback queue on Assistant Core

**Status:** resolved

- [x] **Owner**-only settings on **Assistant Core** persist and validate **Proactive Announcement** rules: `proactive_enabled`, `quiet_hours_start`, `quiet_hours_end`, `announcement_cooldown_seconds`, `arrival_trigger_device_ids`, `person_user_mappings` (mapping **Home Assistant** `person.*` entities to Aegis **User** accounts), and per-**User** `allow_spoken_briefing_on_arrival` (defaulting to `false`).
- [x] The Home Assistant **Device Bridge** forwards configured presence/door/motion/`person.*` state transitions (including previous and new states in event attributes) through the existing authenticated **Device Bridge** alert webhook without adding Home Assistant-specific polling to **Assistant Core**.
- [x] A deterministic rule evaluator registered on **Assistant Core**'s existing bridge alert listener runs before any LLM call and triggers only on genuine arrival transitions outside configured Quiet Hours and outside the active cooldown window.
- [x] By default (and whenever a generic door/motion sensor fires without a uniquely identified returning **User**), the generated **Proactive Announcement** contains only shared household information (greeting, indoor/outdoor weather, public home status) and never discloses private **Task**, **Memory**, or **Sandbox** content.
- [x] When a mapped `person.*` arrival transition positively identifies a single **User** AND that **User** has `allow_spoken_briefing_on_arrival` enabled, the **Proactive Announcement** may include a brief spoken summary of that **User**'s non-sensitive **Home Briefing** items without exposing secrets or private notifications.
- [x] Every evaluated presence event records an immutable **Receipt** noting trigger device, privacy scope (`shared_room` or `user_opted_in`), and outcome (`spoken`, `suppressed_quiet_hours`, `suppressed_cooldown`, `suppressed_disabled`, or `suppressed_non_arrival`), and enqueues spoken announcements into the target **Voice Station** playback queue with a short TTL.
- [x] An **Owner**-only `test-announcement` endpoint allows previewing and enqueuing a simulated arrival announcement immediately.
- [x] Automated ASGI integration tests at Seam 1 verify arrival vs non-arrival transitions, Quiet Hours (including overnight windows crossing midnight), cooldown suppression, shared-only privacy for generic sensors, opt-in **Home Briefing** gating for mapped `person.*` arrivals, **Receipt** recording, and `test-announcement`.

## Comments

- Resolved on `feat/aegis-home-node-voice-station` in commits `0f72e4c`, `9753092`, and `3535d35`. Verified with full offline pytest suite (`198 passed`).

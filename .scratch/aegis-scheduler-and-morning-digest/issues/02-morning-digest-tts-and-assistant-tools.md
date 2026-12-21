# 02: Build Morning Digest composer, Voice Station TTS delivery, and Assistant scheduling tools

**What to build:** Deliver an automated **Morning Digest** that combines outdoor weather, shared **Connected Device** status, optional news headlines via **SearXNG** **Web Source** (under **Taint Lock**), and privacy-gated personal **Task** and **Home Briefing** items, plays concise Vietnamese spoken output through a target **Voice Station**, exposes a clean extension seam for future **External Connector** sources, and equips **Assistant** with **User**-scoped tools to schedule, inspect, pause, resume, cancel, and run routines on demand.

**Blocked by:** 01 — Update domain model and build core Scheduled Routine engine and SQLite store

**Status:** ready-for-agent

- [ ] The **Morning Digest** composer collects live outdoor weather, **Home Assistant** **Connected Device** highlights, optional public news snippets via **SearXNG** **Web Source** (marked untrusted under **Taint Lock**), and pluggable extra-section providers for future **External Connector** sources (such as calendar, tasks, and email).
- [ ] Personal **Task** and **Home Briefing** items are included in spoken **Voice Station** playback ONLY when the routine explicitly opts in (`allow_personal_spoken_digest=true` for a target station); when disabled (the default), spoken output contains only shared/public household info while the full personal digest text is stored privately for the owning **User**.
- [ ] Executing a **Morning Digest** routine enqueues natural spoken Vietnamese TTS onto the configured **Voice Station** playback queue (skipping audio during Quiet Hours unless explicitly forced by a manual test run), logs the run result and digest preview, and records a **Receipt**.
- [ ] **Assistant** exposes **User**-scoped tools (`schedule_routine`, `list_scheduled_routines`, `pause_scheduled_routine`, `resume_scheduled_routine`, `cancel_scheduled_routine`, `run_morning_digest_now`) bound to the calling **User**'s **Access Policy** and strictly excluded from anonymous `Shared Room` voice sessions, with end-to-end automated tests verifying privacy gating, Quiet Hours, **Taint Lock**, and tool isolation.

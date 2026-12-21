# 03: Add Scheduled Routine and Morning Digest management API and Owner Console UI

**What to build:** Give **Owner** full visibility and control over **Scheduled Routine**s and **Morning Digest** directly inside **Owner Console** backed by authenticated **Assistant Core** REST APIs, including configuring the daily morning briefing time, target **Voice Station**, personal spoken privacy toggle, news query, viewing run history and latest generated digest, managing general routines, and triggering a 1-click live test playback.

**Blocked by:** 01 — Update domain model and build core Scheduled Routine engine and SQLite store, 02 — Build Morning Digest composer, Voice Station TTS delivery, and Assistant scheduling tools

**Status:** resolved

- [x] **Assistant Core** exposes **Owner**-authenticated REST endpoints to list, create, update (schedule expression, enabled/paused status, target **Voice Station**, personal spoken privacy toggle, news toggle/query), delete, inspect execution logs and latest digest text, and trigger an immediate test run of a **Scheduled Routine** or **Morning Digest** (recording **Receipt** audit entries for administrative mutations).
- [x] **Owner Console** includes a dedicated **Scheduled Routine** & **Morning Digest** panel where **Owner** can configure the morning digest schedule, select the target **Voice Station**, toggle personal spoken briefing opt-in, enable/configure **SearXNG** news headlines, run a 1-click **Morning Digest** test (with optional audio playback), manage custom **Scheduled Routine**s, and inspect recent run logs and latest digest output.
- [x] Automated API and UI tests verify **Owner**-only authorization (rejecting non-**Owner** callers), full CRUD + pause/resume + run-now flows, run-log and latest-digest retrieval, **Receipt** recording, and **Owner Console** wiring.

## Comments

- Implemented in `8c6b54a` and refined after dual-axis Standards + Spec review in `4b94e13` (routing ad-hoc Morning Digest runs through `RoutineScheduler` `Semaphore(1)`, enforcing cross-station privacy isolation, defaulting `force_speak=False`, trimming unrequested API fields, and adding custom routine Edit UI in **Owner Console**).
- Verified: `node --check ui/app.js` -> exit `0`; full offline `pytest -q` -> `289 passed, 2 deselected, 0 failed`.

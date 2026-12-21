# 02: Google Calendar, Google Tasks, and Gmail connectors, Morning Digest providers, and Assistant tools

**What to build:** Connect **Google Calendar** (two-way read and event creation), **Google Tasks** (two-way read and task creation), and **Gmail** (strictly read-only unread/important message summaries under **Taint Lock**) to **Assistant Core**, automatically enriching **Morning Digest** via its pluggable provider seam and exposing **User**-scoped **Assistant** tools strictly isolated from `Shared Room`.

**Blocked by:** 01 — Encrypted per-User OAuth 2.0 vault, Google OAuth flow, and External Connector store

**Status:** resolved

- [x] **Assistant Core** implements Google **External Connector** clients with automatic 401 token refresh: **Google Calendar** (list upcoming events and create new calendar events), **Google Tasks** (list pending tasks and create new tasks), and **Gmail** (strictly read-only unread/important message summaries with OTP/secret redaction and prompt-injection sanitization — no send, delete, or modify operations).
- [x] Three pluggable **Morning Digest** section providers register cleanly with the digest composer so connected **User**s receive today's Google Calendar schedule, pending Google Tasks, and sanitized unread Gmail summaries — all marked personal (gated by `allow_personal_spoken_digest` for **Voice Station** TTS) and with Gmail additionally marked untrusted under **Taint Lock**.
- [x] **Assistant** exposes five **User**-scoped tools (`list_google_calendar_events`, `create_google_calendar_event`, `list_google_tasks`, `create_google_task`, `list_unread_gmail_summaries`) with `LOW` **Risk Tier** for reads and `MEDIUM` **Risk Tier** for calendar/task writes, two-way **Taint Lock** enforcement (marking private data tainted on all reads and untrusted external data tainted on Gmail reads, blocking untainted/tainted unsafe flows), immutable **Receipt** coverage, and strict exclusion from anonymous `Shared Room` voice sessions.
- [x] Automated offline tests verify all three Google clients (including 401 refresh and OTP/injection redaction), **Morning Digest** privacy gating and graceful degradation when disconnected, **Assistant** tool execution and **Taint Lock** enforcement, cross-**User** isolation, and `Shared Room` exclusion.

## Comments
- Implemented on `feat/gconn-02` (`3b6a3aa`), merged into `feat/aegis-google-external-connectors`, and hardened in code-review fix commit `4345f37` (multi-turn `session_has_untrusted_external_data` Taint Lock wiring, `_SECRET_PERSIST_BLOCKED_TOOLS` covering Calendar/Tasks writes, broadened Google/2FA/hyphenated OTP redaction, Calendar invite prompt-injection sanitization, idempotent `MorningDigestComposer.register_provider`).
- Verified via `tests/test_google_connectors_and_tools.py` and full offline suite (`307 passed, 2 deselected, 0 failed`).

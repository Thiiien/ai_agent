# 01: Voice Station settings, Shared Room execution scope, and playback queue on Assistant Core

**What to build:** Enable **Assistant Core** to manage **Voice Station** configuration and live station status (multi-room ready via `station_id` and `room_area`), execute ambient voice turns strictly within a restricted **Shared Room** security scope that enforces pre-LLM **Access Policy** and escalates `HIGH` **Risk Tier** commands to a mobile **Approval Request**, and maintain a per-station spoken playback queue with an **Owner**-only `test-speak` trigger.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] **Owner**-only endpoints read and update **Voice Station** settings persisted in SQLite (`enabled`, free-form `wake_name`, `wake_aliases`, `language`, `stt_model`, `tts_engine` defaulting to offline `piper` with optional `edge_tts`, `tts_voice`, `input_device`, `output_device`, `vad_threshold`, `barge_in_enabled`) and reject non-**Owner** callers with HTTP `403`.
- [x] **Voice Station** instances can register/report live status (including `station_id`, `room_area`, available input/output audio devices, active listening state, active engines, and microphone/speaker availability) and fetch the latest effective configuration so changes take effect without restarting the **Home Node**.
- [x] A dedicated **Voice Station** turn endpoint executes **Assistant** interactions in a **Shared Room** scope separated from **Owner** privileges: it can answer general home queries, retrieve `public` **Knowledge Document** entries, and control public `LOW`/`MEDIUM` **Risk Tier** **Connected Device** endpoints, while deterministically blocking access to any **User**'s private **Sandbox**, **Memory**, **Task**, private **Knowledge Document**, or **Companion Device** tools.
- [x] When a **Voice Station** command targets a `HIGH` **Risk Tier** action (such as unlocking a door), **Assistant Core** refuses immediate execution, creates a standard pending **Approval Request** targeting the authorized **User**/**Owner**'s **Companion Device**, records an immutable **Receipt**, and returns a concise spoken reply telling the speaker to confirm on their phone.
- [x] Every **Voice Station** turn and denial is recorded in the immutable **Receipt** ledger with station metadata.
- [x] A per-station spoken playback queue with short TTL expiration supports enqueuing spoken messages (including an **Owner**-only `test-speak` endpoint) and acknowledging/polling queued items by `station_id`.
- [x] Automated ASGI integration tests at Seam 1 verify **Owner**-only config enforcement, **Shared Room** isolation of private data, `LOW`/`MEDIUM` device control, `HIGH` **Risk Tier** escalation to **Approval Request**, **Receipt** logging, and playback queue TTL behavior.

## Comments

- Resolved on `feat/aegis-home-node-voice-station` in commits `4efc232` and `3535d35`. Verified with full offline pytest suite (`198 passed`).

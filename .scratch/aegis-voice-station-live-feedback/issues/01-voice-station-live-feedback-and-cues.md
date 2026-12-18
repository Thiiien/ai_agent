# 01: Voice Station live audio cues, Owner Console live monitor, and clean recognition logs

**What to build:** Give the **Owner** and household members immediate, unmistakable feedback whenever the **Voice Station** hears speech, matches the wake name, waits for **Assistant Core** to respond, or hits a timeout/error—through three distinct acoustic cues on the speaker, instant state/transcript updates displayed in a live-refreshing monitor on the **Owner Console**, and clean single-line recognition logs without 1-second HTTP poll noise.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] The **Voice Station** plays three distinct short acoustic cues on the speaker: a rising two-note wake chime when the wake name matches and listens for a command, a brief processing confirmation beep immediately before submitting a recognized command to **Assistant Core**, and a low short tone when follow-up listening times out or a turn fails.
- [x] The **Voice Station** pushes a heartbeat update to **Assistant Core** immediately whenever its listening state transitions (`idle`, `listening`, `processing`, `speaking`, `muted`, `degraded`) or a new utterance is transcribed, including ephemeral in-memory fields `last_heard_text`, `last_wake_matched`, `last_reply_preview`, and `last_heard_at` (never persisted to disk).
- [x] Only the **Owner** can read live station state and `last_heard_text` via the **Owner Console** stations endpoint (non-**Owner** **User**s remain rejected with HTTP `403`).
- [x] While the **Home Node & Voice Station** tab is open in the **Owner Console**, live station cards auto-refresh every ~1.5 seconds (pausing when switching away from the tab or when the document is hidden) and clearly display the live Vietnamese listening phase (*Đang trực mic*, *Đang chờ câu lệnh*, *Đang chờ Assistant phản hồi...*, *Đang phát loa*, *Đang tắt mic*, *Thiếu thiết bị âm thanh*) alongside a **"Vừa nghe thấy"** box showing the latest transcript, whether the wake name matched, and the latest reply preview.
- [x] The **Voice Station** worker suppresses repetitive 1-second HTTP poll info logs and logs one concise info line per transcribed utterance showing the heard text, wake-match result, and state transition.
- [x] Automated tests cover all three acoustic cues (`wake`, `processing`, `error`), immediate transition heartbeats with `last_heard_text`/`last_wake_matched`/`last_reply_preview`, **Owner**-only access to live monitor fields, and **Owner Console** live monitor HTML/JS bindings.

## Comments

- Resolved on `feat/aegis-voice-station-live-feedback` in commits `163ca7d` and `c0b87d0`. Verified with `node --check ui/app.js` and full offline pytest suite (`205 passed`).

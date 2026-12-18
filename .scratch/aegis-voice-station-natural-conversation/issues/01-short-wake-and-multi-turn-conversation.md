# 01: Responsive short wake activation and natural multi-turn Voice Station conversation

**What to build:** Make hands-free conversation with **Assistant** via the **Voice Station** feel immediate and natural: tune speech segmentation so short 2–3 syllable wake names reliably activate without manual test buttons while still ignoring transient clicks, extend the post-wake listening window to ~6 seconds, preserve **Session** context across consecutive turns within a 2-minute window, and automatically open a polite ~6-second continuation listening window after each spoken reply so household members can converse back and forth without repeating the wake name on every sentence.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Short 2–3 syllable wake calls (~0.2s–0.35s active speech, including brief inter-syllable pauses) reliably pass speech segmentation and trigger hands-free wake recognition without being silently dropped, while isolated transient clicks shorter than ~0.19s are still ignored.
- [x] After a wake-only call triggers the wake chime, the **Voice Station** waits ~6 seconds for the speaker to begin their command (instead of aborting after ~1.9 seconds), playing the error cue only when a wake-triggered command times out without speech.
- [x] Consecutive voice turns within a 2-minute inactivity window reuse the same **Session** identifier when calling **Assistant Core** so **Assistant** remembers prior context; after 2 minutes of inactivity (or when a conversation is explicitly dismissed), the next turn starts a fresh **Session**.
- [x] After **Assistant** finishes speaking a conversation reply (and echo cooldown clears), the **Voice Station** automatically enters a ~6-second continuation listening window so the speaker can ask a follow-up question directly without repeating the wake name; if the speaker stays silent until the continuation window expires, the station returns quietly to `idle` without playing an error cue.
- [x] Speaking a polite end-of-conversation phrase during the continuation window (such as *"cảm ơn"*, *"thôi"*, *"thôi nhé"*, *"dừng lại"*, *"tạm biệt"*, *"thank you"*, *"stop"*, *"bye"*) ends the conversation gracefully, returns quietly to `idle` without calling **Assistant Core** or playing an error cue, and resets the active **Session**.
- [x] Queued **Proactive Announcement** playback continues to yield while an active reply or wake follow-up is in progress and resumes once the station returns to `idle`; offline `Piper` remains the default TTS engine.
- [x] Automated tests verify short-wake activation vs click rejection, ~6-second wake follow-up timeout, 2-minute **Session** reuse and expiration, post-reply silent continuation listening + quiet timeout, polite end-of-conversation phrases, and self-echo rejection during continuation.

## Comments

- Resolved on `feat/aegis-voice-station-natural-conversation` in commits `d36827b` and `b584cbc`. Verified with full offline pytest suite (`220 passed`).

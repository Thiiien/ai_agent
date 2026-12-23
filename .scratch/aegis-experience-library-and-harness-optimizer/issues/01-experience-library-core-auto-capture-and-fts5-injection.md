# 01: Experience Library core, auto-capture from tool errors, and FTS5 prompt injection

**What to build:** Establish the system-scoped, **Owner**-governed **Experience Library** (distinguished cleanly from **Memory** and **Knowledge Base** in the domain glossary and ADR 0011) so **Assistant Core** captures structured `cue / lesson / evidence` operational lessons from failed or denied tool calls as `pending` drafts, lets the **Owner** review and approve them into `active` status, mirrors them to a readable `INDEX.md`, and injects up to 5 relevant `active` lessons (bounded within a strict character/token budget via SQLite FTS5) into **Assistant**'s system prompt without inflating context or risking prompt poisoning.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Domain glossary defines **Experience Library**, **Harness Surface**, and **Harness Proposal** cleanly without mixing them with **Memory**, **Learned Knowledge**, or **Receipt**, and ADR 0011 records the architectural trade-offs (Markdown-only surface, `pending`-first anti-poisoning governance, and `k=1` offline probe).
- [x] **Experience Library** persists structured `cue`, `lesson`, `evidence`, `domain`, `source`, `status` (`pending` / `active` / `rejected`), timestamps, and hit/dedup counters in SQLite with an FTS5 search index and keeps a synchronized human-readable `INDEX.md` inside the runtime data directory.
- [x] Every stored lesson passes **Secret Guard** and PII/injection scrubbing before persistence, deduplicates by `domain + cue`, and is strictly blocked from auto-capture whenever the originating turn carries an active **Taint Lock** (from **Web Source** or untrusted external notifications).
- [x] Non-transient tool `error` and `denied` outcomes in the risk-gate flow automatically record a `pending` draft lesson (never auto-`active`), while transient network/timeout errors are ignored to prevent noise.
- [x] Active lesson retrieval selects at most 5 `active` lessons (total <= 1,500 characters) matching the turn's active tool domains and FTS5 query on the user's message, injecting them concisely into **Assistant**'s system prompt without exceeding the local context budget or adding any external dependency.
- [x] Direct-**Owner**-only API endpoints allow listing, creating, editing, approving (`active`), rejecting, and deleting lessons (rejecting unauthenticated, non-**Owner**, and impersonated requests with 401/403) and record signed **Receipt**s for governance state changes.
- [x] Automated offline unit and API tests verify schema/FTS5 retrieval, dedup, **Secret Guard** redaction, **Taint Lock** suppression, auto-capture from tool errors, prompt budget cap, `INDEX.md` export, and direct-**Owner** access boundaries.

## Comments

- Resolved in `8624dff` and hardened in dual-axis review fix `22d0d52` on `feat/aegis-experience-library-and-harness-optimizer`.

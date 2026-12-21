# 01: Update domain model and build core Scheduled Routine engine and SQLite store

**What to build:** Establish canonical domain definitions for **Scheduled Routine**, **Morning Digest**, and **External Connector** (recording the architectural decision for bounded background routines and future OAuth/desktop extensions), and build the persistent SQLite **Scheduled Routine** store, timezone-aware `cron`/`interval`/`once` schedule evaluator, and single-concurrency background scheduler integrated into **Assistant Core** with full **User** ownership, **Access Policy**, **Risk Tier**, Quiet Hours, and **Receipt** enforcement.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] The project glossary defines **Scheduled Routine**, **Morning Digest**, and **External Connector** cleanly alongside harmonized **Task** and **Home Briefing** definitions, and a new ADR records the architectural trade-offs for bounded background scheduling, privacy-gated spoken digests, encrypted OAuth connectors, and Owner-only desktop automation.
- [ ] **Assistant Core** persists **Scheduled Routine** records (`cron`, `interval`, and `once` schedules, timezone, `user_id`, status, `next_run`, `last_run`, routine kind, metadata) and execution run logs in SQLite, computing next run timestamps with standard-library code without adding third-party cron dependencies.
- [ ] A background scheduler loop integrated into **Assistant Core** startup/shutdown polls due routines with bounded concurrency (at most one active routine at a time to protect 4-core CPU hosts), runs routine prompts in an isolated context bound to the owning **User**'s **Access Policy**, blocks unattended `HIGH` **Risk Tier** actions safely, enforces Quiet Hours on spoken output, and appends immutable **Receipt** records alongside run logs.
- [ ] Automated tests verify `cron`/`interval`/`once` next-run calculation (including timezone and invalid expression rejection), SQLite CRUD and run-log persistence, isolated **User** execution with `HIGH`-risk blocking, one-time completion transitions, and immutable **Receipt** generation.

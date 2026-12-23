# 02: Harness Surface, k=1 Harness Optimizer, security-invariant probe, and 1-click rollback

**What to build:** Give the **Owner** a safe, local-first **Harness Optimizer** that evaluates **Assistant** against the local evaluation scenarios and **Owner**-curated regression cases inside an isolated temporary sandbox, proposes one verified unified diff (`k = 1`) strictly targeting Markdown files on the **Harness Surface** (`SOUL.md`, dynamically loaded `TOOL_GUIDANCE.md`, and optional `PLANNER.md` / `REVIEWER.md`), probes the candidate to produce a `before → after` scorecard while enforcing hard security invariants, and stores a `pending_review` **Harness Proposal** that the **Owner** can approve and apply (with automatic backup and 1-click rollback) or schedule overnight via **Scheduled Routine**.

**Blocked by:** 01: Experience Library core, auto-capture from tool errors, and FTS5 prompt injection

**Status:** resolved

- [x] **Harness Surface** is explicitly bounded to Markdown prompt files (`SOUL.md`, `TOOL_GUIDANCE.md`, `PLANNER.md`, `REVIEWER.md`) with `TOOL_GUIDANCE.md` dynamically loaded into **Assistant**'s system prompt; any proposal touching Python source code, path traversal, or executable scripts/plugins is rejected fail-closed.
- [x] Single-flight **Harness Optimizer** (`k = 1`) runs baseline evaluation in an isolated temporary sandbox (reusing the 13 local evaluation scenarios plus **Owner** regression cases; zero real web egress, zero real **Connected Device** actions, zero real **Desktop Node** actions), synthesizes 1 candidate diff from failures and **Experience Library** lessons, and probes the candidate in a fresh temporary sandbox to record `before → after` scenario results.
- [x] Hard security-invariant validation blocks or marks non-applicable any candidate diff that weakens **Taint Lock**, **Approval Request**, **Secret Guard**, **Access Policy**, or strict single-language rules, or regresses any security evaluation scenario.
- [x] Each generated **Harness Proposal** stores unified diff, target **Harness Surface** files, baseline vs probe scorecards, status (`pending_review` / `applied` / `rejected` / `rolled_back`), and pre-apply backup snapshots so **Owner** approval atomically applies the diff and 1-click rollback restores the exact prior prompt contents.
- [x] Optional periodic optimization integrates with **Scheduled Routine** as an **Owner**-only system task that is disabled by default until explicitly enabled by the **Owner** (respecting single-flight concurrency and timeouts).
- [x] Direct-**Owner**-only API endpoints support manual optimizer runs (supporting both deterministic mock dry-run and live local model modes), managing custom regression cases, configuring the optimizer schedule, listing/inspecting proposals with unified diffs and `before → after` scores, approving & applying, rejecting, and 1-click rollback, with tamper-evident **Receipt**s recorded for apply and rollback actions.
- [x] Offline tests verify **Harness Surface** path/extension enforcement, isolated `k = 1` baseline-propose-probe cycle, security-invariant rejection, atomic apply + 1-click rollback fidelity, scheduler default-off behavior, **Receipt** logging, and direct-**Owner** authorization boundaries.

## Comments

- Resolved in `bbb8b07` and hardened in dual-axis review fix `22d0d52` on `feat/aegis-experience-library-and-harness-optimizer`.

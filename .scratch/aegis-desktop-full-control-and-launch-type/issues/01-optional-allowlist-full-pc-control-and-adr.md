# 01: Optional app allowlist (Full PC Control under `HIGH` Approval Request), ADR 0010 update, and Owner Console wording

**What to build:** Allow **Owner** to grant **Assistant** full desktop control across all applications on connected **Desktop Node**s simply by leaving the application allowlist empty—without manually pre-listing every app—while keeping every core safety guarantee intact (direct **Owner**-only isolation, disabled-by-default switch, mandatory `HIGH` **Risk Tier** **Approval Request** before every desktop action, two-way **Taint Lock**, Secret Guard, **Kill Switch**, and immutable Ed25519 **Receipt** auditing), and still strictly enforcing the allowlist whenever **Owner** chooses to configure specific apps.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Architecture documentation updates ADR 0010 to record the optional allowlist policy (empty allowlist permits all desktop applications under direct **Owner** `HIGH` **Approval Request** gating; non-empty allowlist restricts observations and actions strictly to listed applications).
- [x] Shared desktop policy enforcement in both **Assistant Core** and **Desktop Node** permits any target application (and untargeted snapshots/actions) when `allowed_apps` is empty, while continuing to enforce curated-tool allowlisting, conflicting-app rejection, strict allowlist + `@snap` binding when `allowed_apps` is non-empty, and all **Owner**-only / **Taint Lock** / `HIGH` **Approval Request** / Secret Guard / **Kill Switch** invariants.
- [x] **Owner Console**'s desktop control panel and setup documentation clearly describe the empty-allowlist full-control mode (and optional per-app restriction mode) with XSS-safe rendering and valid JavaScript syntax.
- [x] Automated offline tests cover both empty-allowlist full-control mode (observation and action allowed under **Owner** `HIGH` **Approval Request**) and non-empty allowlist restriction mode (disallowed apps and `@snap` mismatches still blocked fail-closed), plus **Owner Console** UI contract and `node --check`.

## Comments
- Implemented on `feat/dfull-01` (`6296e73`), merged into `feat/aegis-desktop-full-control-and-launch-type`, and hardened in review-fix commit `4a7c30b` (Secret Guard enforced at `guards.py` trust boundary for Hub/Worker/MCP, fail-closed `allowed_apps` list requirement in `DesktopNodeWorker`, `ref`/`ref_id` conflict smuggling rejection, `GLOSSARY.md` optional allowlist note, and `formatDesktopScopeSummary` helper in `ui/app.js`).
- Verified via `node --check ui/app.js` and full offline suite (`365 passed, 2 deselected, 0 failed`).

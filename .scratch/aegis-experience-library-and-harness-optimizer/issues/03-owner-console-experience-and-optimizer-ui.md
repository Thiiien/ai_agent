# 03: Owner Console UI for Experience Library, 1-click chat lesson capture, and Harness Optimizer review

**What to build:** Expose the full **Experience Library** and **Harness Optimizer** workflow in **Owner Console** so the **Owner** can capture lessons in one click directly from any **Assistant** reply in chat, curate and approve `pending` lessons, manage regression cases, toggle or manually trigger **Harness Optimizer** runs, inspect **Harness Proposal** `before → after` scorecards and unified diffs safely, and execute Approve & Apply, Reject, or 1-click Rollback without leaving the browser.

**Blocked by:** 01: Experience Library core, auto-capture from tool errors, and FTS5 prompt injection, 02: Harness Surface, k=1 Harness Optimizer, security-invariant probe, and 1-click rollback

**Status:** resolved

- [x] **Owner Console** adds a dedicated **Experience & Optimizer** navigation tab strictly accessible to direct **Owner** sessions, displaying **Experience Library** lessons filtered by status (`pending`, `active`, `rejected`) with inline edit, Approve, Reject, Delete, and manual lesson creation controls.
- [x] **Assistant** chat bubbles in **Owner Console** include a lightweight 1-click **"Ghi bài học"** action allowing the **Owner** to open a pre-filled form (capturing cue/evidence context safely) and submit a new `pending` lesson straight into the **Experience Library**.
- [x] The **Experience & Optimizer** tab lets the **Owner** add/delete custom regression cases, toggle and configure the overnight optimizer schedule (default disabled), and click **"Chạy tối ưu ngay"** with live status feedback.
- [x] **Harness Proposal** cards display status badges, `before → after` evaluation score comparisons, security-invariant check badges, XSS-safe plain-text unified diff previews, and working **Approve & Apply**, **Reject**, and **Rollback 1-click** actions with clear confirmation and refresh behavior.
- [x] Frontend JavaScript passes syntax validation (`node --check`) and automated UI contract + direct-**Owner** API integration tests verify all new controls, XSS-safe rendering, and end-to-end approve/apply/rollback flows.

## Comments

- Resolved in `166d40b` and hardened in dual-axis review fix `22d0d52` on `feat/aegis-experience-library-and-harness-optimizer`.

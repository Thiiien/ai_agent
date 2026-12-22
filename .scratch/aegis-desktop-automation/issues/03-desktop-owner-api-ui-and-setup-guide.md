# 03: Desktop automation Owner REST API, Owner Console control panel, and setup guide

**What to build:** Give **Owner** full operational control over `agent-desktop` automation from **Owner Console** backed by **Owner**-authenticated **Assistant Core** REST APIs—allowing **Owner** to inspect binary/driver/process health, toggle desktop automation on or off, configure the allowed applications list, run an on-demand connectivity check, trigger an immediate kill-switch to halt the MCP subprocess, and follow a concise setup guide for Windows, macOS, and Linux.

**Blocked by:** 01 — `agent-desktop` MCP client, snapshot sanitization, app allowlist, and kill-switch, 02 — Owner-only Desktop Assistant tools, `HIGH` Risk Tier Approval Request, and Taint Lock

**Status:** resolved

- [x] **Assistant Core** exposes **Owner**-authenticated REST endpoints to inspect desktop automation status (enabled state, binary availability, OS driver health, running MCP process status, curated tool counts, and app allowlist), update enabled state and app allowlist, run an on-demand `agent-desktop` connectivity/status check, and trigger the immediate **Kill Switch**—rejecting unauthenticated and non-**Owner** callers and appending immutable `owner.admin.v1` **Receipt** entries for every state-changing operation without leaking secrets.
- [x] **Owner Console** provides a dedicated **Điều khiển máy tính (`agent-desktop`)** control panel showing live status badges (disabled by default, binary/driver readiness, active MCP process state, `HIGH` **Approval Request** + **Taint Lock** policy summary), an enable/disable toggle and app-allowlist editor, a **"Kiểm tra agent-desktop"** action button, a prominent **"Ngắt khẩn cấp (Kill Switch)"** button, and an inline installation quick-guide—all rendered XSS-safely with valid JavaScript syntax.
- [x] Concise setup documentation guides **Owner** through installing `agent-desktop` on Windows (UI Automation), macOS (Accessibility permissions), and Linux (AT-SPI), configuring the app allowlist, enabling desktop control safely, and using the **Kill Switch** and **Approval Request** workflow.
- [x] Automated API and UI tests verify **Owner**-only authorization (`401`/`403` enforcement), configuration persistence and validation, on-demand connectivity check (both healthy and missing-binary states), **Kill Switch** execution, `owner.admin.v1` **Receipt** auditing, **Owner Console** UI contract and XSS-safe rendering, setup guide coverage, and JavaScript syntax validity.

## Comments
- Implemented on `feat/desk-03` (`a5af275`), merged into `feat/aegis-desktop-automation`, and hardened in review-fix commit `98b14da` (cached OS `driver_healthy`/`driver_error`/`last_probed_at` exposed on `GET /status` and accurately rendered across all 4 badge states in `ui/app.js`, subprocess closed on `binary_path` update or disable, pending approvals cancelled on disable/kill-switch, strict `agent-desktop` stem check on `binary_path`, scoped XSS test on desktop renderers).
- Verified via `node --check ui/app.js`, `tests/test_desktop_api_ui.py`, and full offline suite (`327 passed, 2 deselected, 0 failed`).

# 01: `agent-desktop` MCP client, snapshot sanitization, app allowlist, and kill-switch

**What to build:** Enable **Assistant Core** to manage an optional, disabled-by-default `agent-desktop mcp` subprocess over standard JSON-RPC `stdio` (using Python standard library with zero new PyPI dependencies) so desktop automation is bounded to a curated core subset of ~10 commands, protected by an application allowlist, serialized execution with timeouts, OTP/secret/prompt-injection sanitization on accessibility snapshots, and an instant kill-switch that terminates the subprocess cleanly.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] **Assistant Core** discovers the local `agent-desktop` binary, keeps desktop automation disabled by default until explicitly enabled by **Owner**, persists desktop automation configuration (enabled flag, application allowlist, and binary/session overrides) in SQLite, and surfaces clear availability/driver health diagnostics when the binary or OS accessibility driver is unavailable.
- [x] A standard-library JSON-RPC 2.0 `stdio` MCP client lazily starts and communicates with `agent-desktop mcp`, exposes only a curated core command subset (observation: `desktop_status`, `desktop_list_apps`, `desktop_list_windows`, `desktop_snapshot`; actions: `desktop_launch`, `desktop_focus_window`, `desktop_click`, `desktop_type`, `desktop_set_value`, `desktop_press`, `desktop_scroll`), enforces single-flight locking with per-call timeouts, and rejects any non-allowlisted tool or target application outside **Owner**'s configured app allowlist.
- [x] Accessibility snapshots and desktop observation outputs are bounded in size and sanitized to redact OTPs, inline secrets, and prompt-injection instructions before entering **Assistant** context; an instant kill-switch disables active execution and terminates the running `agent-desktop` subprocess cleanly, recording immutable **Receipt** entries without leaking secret values.
- [x] Automated offline tests using a deterministic mock `stdio` MCP server verify disabled-by-default enforcement, JSON-RPC lifecycle (`initialize`, tool call, timeout, crash recovery), curated tool and app-allowlist enforcement, snapshot OTP/secret/prompt-injection redaction and size truncation, kill-switch termination, and **Receipt** auditing.

## Comments
- Implemented on `feat/desk-01` (`0240bbc`), merged into `feat/aegis-desktop-automation`, and hardened in review-fix commit `98b14da` (fail-closed `REF_ACTION_TOOLS`/snapshot allowlist & `@snap` binding verification, strict `agent-desktop` binary-stem + `.cmd` metacharacter validation, child env secret filtering, chunked stderr draining, generation race checks, atomic `BEGIN IMMEDIATE` config/kill-switch transactions, real `driver_healthy` payload inspection, pending desktop approval cancellation on kill-switch, XML delimiter & structured password/OTP node redaction).
- Verified via `tests/test_desktop_mcp_client.py` and full offline suite (`327 passed, 2 deselected, 0 failed`).

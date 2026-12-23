# 02: Auto-resolve editable text fields on `desktop_type`/`desktop_set_value` and single-approval `desktop_launch` with `text`

**What to build:** Make opening an application and typing content into it work reliably in a single **Owner** **Approval Request**—and prevent small local LLMs from failing with hallucinated or stale `@ref` IDs—by removing fake example `@ref` literals from tool descriptions, enabling `desktop_type` and `desktop_set_value` to automatically snapshot the target application and resolve its primary editable text field when `ref` is omitted or stale, and supporting an optional `text` parameter on `desktop_launch` (displayed verbatim on the `HIGH` **Approval Request** card and screened by Secret Guard) so requests like *"Mở Notepad và tạo nội dung Chuẩn bị làm việc A"* launch the app and enter the text in one approved step.

**Blocked by:** 01 — Optional app allowlist (Full PC Control under `HIGH` Approval Request), ADR 0010 update, and Owner Console wording

**Status:** resolved

- [x] Desktop tool definitions remove hardcoded fake `@ref` examples from descriptions, accept an optional `ref` on `desktop_type` and `desktop_set_value`, and accept an optional `text` parameter on `desktop_launch` (preserving Secret Guard blocking of inline credentials/secrets and `HIGH` **Risk Tier** **Approval Request** visibility of the exact text to be entered).
- [x] When `desktop_type` or `desktop_set_value` is executed with a missing or stale `@ref` against an allowed target application, the **Desktop Node** MCP client automatically captures a fresh interactive accessibility snapshot of the application, locates the primary editable text field (`textfield`/`textarea`/`document`/`edit` or `TypeText`/`SetValue` action), and enters the text reliably.
- [x] When `desktop_launch` is executed with a non-empty `text` argument, the **Desktop Node** launches and activates the application, waits briefly for its editable text surface to appear via accessibility snapshot, and types the approved `text` into that editor automatically—returning clear status if launch succeeds or if text entry cannot locate an editable field.
- [x] Automated offline tests verify auto-resolution of editable text fields (missing ref and stale-ref recovery), single-approval `desktop_launch(..., text=...)` end-to-end (including Secret Guard rejection when `text` contains a secret/API key), updated **Assistant** routing instructions, and clean full-suite execution.

## Comments
- Implemented on `feat/dfull-02` (`cdb4b01`), merged into `feat/aegis-desktop-full-control-and-launch-type`, and hardened in review-fix commit `4a7c30b` (camelCase/snake_case/`AXSecureTextField`/Vietnamese `mật khẩu` & sensitive/disabled container pruning in `find_editable_text_ref`, 4-tier candidate priority, bounded overall deadline & immediate stop on timeout/unavailable during launch polling, narrowed ref-specific stale-ref markers, outbound control-char stripping, and `SOUL.md` canonical **Desktop Node** term).
- Verified via full offline suite (`365 passed, 2 deselected, 0 failed`).

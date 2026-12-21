# 03: External Connector management API, Owner Console Google OAuth panel, and setup guide

**What to build:** Enable **Owner** to configure Google OAuth credentials, connect or disconnect Google **External Connector**s (**Google Calendar**, **Google Tasks**, and read-only **Gmail**), verify live connector health, and follow a concise setup guide directly from **Owner Console** backed by authenticated **Assistant Core** REST APIs that never expose raw tokens or client secrets.

**Blocked by:** 01 — Encrypted per-User OAuth 2.0 vault, Google OAuth flow, and External Connector store, 02 — Google Calendar, Google Tasks, and Gmail connectors, Morning Digest providers, and Assistant tools

**Status:** resolved

- [x] **Assistant Core** exposes **Owner**-authenticated REST endpoints to read Google **External Connector** status and granted scopes (never returning raw tokens or client secrets), save encrypted Google OAuth Desktop Client ID/Secret configuration, start the PKCE/CSRF OAuth authorization flow, handle the OAuth loopback callback cleanly, run an on-demand connectivity test across Calendar/Tasks/Gmail, and disconnect/wipe stored credentials (recording `owner.admin.v1` **Receipt** entries for mutations).
- [x] **Owner Console** includes a dedicated **External Connector** (Google) panel displaying connection state, scope badges (Calendar 2-way, Tasks 2-way, Gmail read-only), encrypted client-credential form, 1-click **"Kết nối Google (OAuth)"**, **"Kiểm tra kết nối"**, and **"Ngắt kết nối"** actions, with XSS-safe rendering and clean JavaScript syntax.
- [x] Setup documentation concisely guides **Owner** through creating a free personal Google Cloud OAuth Desktop Client ID and connecting Google Calendar, Tasks, and read-only Gmail without storing plaintext secrets.
- [x] Automated API and UI tests verify **Owner**-only authorization (rejecting unauthenticated and non-**Owner** callers), zero secret/token leakage in API responses, OAuth start/callback/test/disconnect flows, `owner.admin.v1` **Receipt** auditing, and **Owner Console** UI contract + JS syntax validity.

## Comments
- Implemented on `feat/gconn-03` (`6950742`), merged into `feat/aegis-google-external-connectors`, and hardened in code-review fix commit `4345f37` (preserved unsaved Client Secret / Redirect URI form inputs across `window.focus`, omitted untrusted `error_description` on unrecognized OAuth callback state, clarified Desktop vs Web redirect URI nuance in `docs/GOOGLE_CONNECTOR_GUIDE.md` and `ui/index.html`).
- Verified via `node --check ui/app.js`, `tests/test_connectors_api_ui.py`, and full offline suite (`307 passed, 2 deselected, 0 failed`).

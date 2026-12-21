# 01: Encrypted per-User OAuth 2.0 vault, Google OAuth flow, and External Connector store

**What to build:** Build the shared **External Connector** credential vault and Google OAuth 2.0 lifecycle inside **Assistant Core** so each **User**'s OAuth credentials are stored encrypted at rest in SQLite using authenticated encryption with a local owner-only key (never plaintext JSON), authorized with PKCE and CSRF state for exact scoped permissions (Google Calendar, Google Tasks, and strictly read-only Gmail), automatically refreshed once on HTTP 401, cleanly revocable/disconnectable, and audited via immutable **Receipt** records.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] **Assistant Core** stores per-**User** **External Connector** credentials encrypted at rest in SQLite using authenticated encryption backed by an auto-generated local key file with owner-only permissions (never writing plaintext access tokens, refresh tokens, or client secrets into SQLite or unencrypted JSON files), strictly isolating credentials by `user_id`.
- [x] The Google OAuth 2.0 flow supports configuring a Google OAuth Desktop Client ID and Secret (from environment or encrypted store), generates an authorization URL with PKCE (`S256`) and expiring single-use CSRF `state` requesting `calendar`, `tasks`, and strictly `gmail.readonly` scopes, validates and exchanges the authorization code on callback, and supports disconnect/wipe.
- [x] A shared authenticated-request wrapper automatically exchanges the stored refresh token once on HTTP 401, persists the rotated encrypted token, and surfaces a clear reconnect error if refresh fails or is revoked; administrative and token lifecycle actions append immutable **Receipt** entries without leaking secret values.
- [x] Automated tests verify authenticated encryption at rest (raw SQLite rows contain no plaintext tokens/secrets), PKCE and CSRF `state` validation (rejecting expired/unknown/replayed states), one-shot HTTP 401 token refresh, disconnect cleanup, cross-**User** isolation, and **Receipt** recording.

## Comments
- Implemented on `feat/gconn-01` (`ba6e64b`), merged into `feat/aegis-google-external-connectors`, and hardened in code-review fix commit `4345f37` (`openid` scope for `id_token` email extraction, exclusive `O_CREAT|O_EXCL` vault key creation, shared loopback `validate_google_redirect_uri`, concurrent 401 single-refresh lock guard, transient 5xx/network refresh handling without permanent `needs_reconnect`).
- Verified via `tests/test_external_connectors_vault.py` and full offline suite (`307 passed, 2 deselected, 0 failed`).

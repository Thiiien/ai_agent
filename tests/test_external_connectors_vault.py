from __future__ import annotations

import asyncio
import base64
import json
import os
import sqlite3
import stat
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from pydantic import ValidationError

from app.connectors import (
    GOOGLE_AUTH_URL,
    GOOGLE_CALENDAR_SCOPE,
    GOOGLE_CORE_SCOPES,
    GOOGLE_GMAIL_READONLY_SCOPE,
    GOOGLE_PROVIDER,
    GOOGLE_REVOKE_URL,
    GOOGLE_TASKS_SCOPE,
    GOOGLE_TOKEN_URL,
    GOOGLE_USERINFO_EMAIL_SCOPE,
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorError,
    ConnectorOAuthStateError,
    ConnectorReconnectRequiredError,
    CredentialVault,
    ExternalConnectorStore,
    GoogleOAuthManager,
    VaultError,
    derive_pkce_challenge,
    generate_pkce_verifier,
)
from app.core.config import Settings
from app.memory.db import init_db
from app.security.receipts import ReceiptLedger, list_recent_receipts, verify_receipt_chain


def _make_jwt_id_token(claims: dict[str, object]) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{header}.{payload}.fake_signature"


class _FakeClock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_vault_authenticated_encryption_tamper_and_wrong_key(tmp_path: Path) -> None:
    key_path = tmp_path / "keys" / "connector_vault.key"
    vault = CredentialVault(key_path)

    secret_payload = {
        "access_token": "ya29.super-secret-access-token",
        "refresh_token": "1//0g-super-secret-refresh-token",
        "client_secret": "GOCSPX-super-secret-client-secret",
    }
    ct1 = vault.encrypt_json(secret_payload)
    ct2 = vault.encrypt_json(secret_payload)

    assert key_path.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600

    # Random nonce per encryption -> distinct ciphertexts; zero plaintext leakage
    assert ct1 != ct2
    assert ct1.startswith("nacl1:")
    for sensitive in secret_payload.values():
        assert sensitive not in ct1

    # Reload from disk using same key file
    reloaded_vault = CredentialVault(key_path)
    assert reloaded_vault.decrypt_json(ct1) == secret_payload
    assert reloaded_vault.decrypt_json(ct2) == secret_payload

    # Tampered ciphertext fails authentication cleanly
    raw = bytearray(base64.urlsafe_b64decode(ct1[len("nacl1:") :]))
    raw[-1] ^= 0xFF
    tampered = "nacl1:" + base64.urlsafe_b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(VaultError):
        reloaded_vault.decrypt_json(tampered)

    # Wrong key fails cleanly
    other_vault = CredentialVault(tmp_path / "keys" / "other.key")
    with pytest.raises(VaultError):
        other_vault.decrypt_json(ct1)

    # Corrupt key file length rejected
    bad_key_path = tmp_path / "keys" / "bad.key"
    bad_key_path.write_text("short", encoding="utf-8")
    with pytest.raises(VaultError):
        CredentialVault(bad_key_path).ensure_key()


def test_settings_google_oauth_fields_and_validation(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        GOOGLE_OAUTH_CLIENT_ID="1234567890-abcdef.apps.googleusercontent.com",
        GOOGLE_OAUTH_CLIENT_SECRET="GOCSPX-env-secret",
        GOOGLE_OAUTH_REDIRECT_URI="http://127.0.0.1:8000/api/connectors/google/callback",
    )
    assert settings.google_oauth_client_id == "1234567890-abcdef.apps.googleusercontent.com"
    assert settings.google_oauth_client_secret == "GOCSPX-env-secret"
    assert settings.resolved_connector_vault_key_path == tmp_path / "data" / "keys" / "connector_vault.key"

    with pytest.raises(ValidationError):
        Settings(_env_file=None, GOOGLE_OAUTH_REDIRECT_URI="javascript:alert(1)")


async def test_encrypted_at_rest_in_sqlite_no_plaintext_secrets_or_json(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "ai_agent.db"
    vault = CredentialVault(data_dir / "keys" / "connector_vault.key")
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        GOOGLE_OAUTH_CLIENT_ID="env-client-id-123456.apps.googleusercontent.com",
        GOOGLE_OAUTH_CLIENT_SECRET="GOCSPX-env-fallback-secret",
    )
    store = ExternalConnectorStore(db_path, vault, settings=settings)

    # Env fallback works when DB config not yet saved
    env_cfg = await store.get_oauth_client_config(GOOGLE_PROVIDER)
    assert env_cfg is not None
    assert env_cfg.source == "env"
    assert "GOCSPX-env-fallback-secret" not in repr(env_cfg)

    # Encrypted DB config takes precedence over env
    db_client_id = "999888777666-desktop.apps.googleusercontent.com"
    db_client_secret = "GOCSPX-db-stored-ultra-secret-999"
    saved_meta = await store.save_oauth_client_config(
        GOOGLE_PROVIDER,
        client_id=db_client_id,
        client_secret=db_client_secret,
        redirect_uri="http://127.0.0.1:8000/api/connectors/google/callback",
    )
    assert saved_meta["client_configured"] is True
    assert db_client_secret not in json.dumps(saved_meta)

    loaded_cfg = await store.get_oauth_client_config(GOOGLE_PROVIDER)
    assert loaded_cfg is not None
    assert loaded_cfg.source == "store"
    assert loaded_cfg.client_id == db_client_id
    assert loaded_cfg.client_secret == db_client_secret

    access_tok = "ya29.a0AfH6SM_ACCESS_SECRET_VALUE_12345"
    refresh_tok = "1//0g_REFRESH_SECRET_VALUE_67890"
    status = await store.upsert_tokens(
        "owner",
        GOOGLE_PROVIDER,
        access_token=access_tok,
        refresh_token=refresh_tok,
        expires_at="2027-01-01T00:00:00Z",
        scopes=GOOGLE_CORE_SCOPES,
        account_email="owner@example.com",
    )
    assert status["connected"] is True
    assert status["account_email"] == "owner@example.com"
    assert access_tok not in json.dumps(status)
    assert refresh_tok not in json.dumps(status)
    assert db_client_secret not in json.dumps(status)

    bundle = await store.get_token_bundle("owner", GOOGLE_PROVIDER)
    assert bundle is not None
    assert bundle.access_token == access_tok
    assert bundle.refresh_token == refresh_tok
    assert access_tok not in repr(bundle)
    assert refresh_tok not in repr(bundle)

    # Inspect raw SQLite rows AND raw SQLite file bytes -> zero plaintext tokens or client secrets!
    with sqlite3.connect(str(db_path)) as conn:
        cfg_row = conn.execute(
            "SELECT provider, encrypted_config FROM oauth_client_configs WHERE provider = 'google'"
        ).fetchone()
        conn_row = conn.execute(
            "SELECT user_id, provider, encrypted_tokens, last_error FROM external_connectors WHERE user_id = 'owner'"
        ).fetchone()
    assert cfg_row is not None and str(cfg_row[1]).startswith("nacl1:")
    assert conn_row is not None and str(conn_row[2]).startswith("nacl1:")

    raw_db_bytes = db_path.read_bytes()
    for secret_val in (access_tok, refresh_tok, db_client_secret):
        assert secret_val.encode("utf-8") not in raw_db_bytes

    # No plaintext JSON credential files anywhere under data_dir
    json_files = list(data_dir.rglob("*.json"))
    assert json_files == []


async def test_pkce_s256_scope_guard_and_csrf_state_validation(tmp_path: Path) -> None:
    verifier = generate_pkce_verifier()
    assert 43 <= len(verifier) <= 128
    challenge = derive_pkce_challenge(verifier)
    assert "=" not in challenge
    assert len(challenge) == 43

    db_path = tmp_path / "ai_agent.db"
    init_db(db_path)
    vault = CredentialVault(tmp_path / "keys" / "connector_vault.key")
    store = ExternalConnectorStore(db_path, vault)
    await store.save_oauth_client_config(
        GOOGLE_PROVIDER,
        client_id="client-id-1234567890.apps.googleusercontent.com",
        client_secret="GOCSPX-secret-abc",
    )

    clock = _FakeClock()
    captured_token_requests: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == GOOGLE_TOKEN_URL
        form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
        captured_token_requests.append(form)
        return httpx.Response(
            200,
            json={
                "access_token": "ya29.fresh-access-token",
                "refresh_token": "1//0g-fresh-refresh-token",
                "expires_in": 3600,
                "token_type": "Bearer",
                "scope": " ".join(GOOGLE_CORE_SCOPES),
                "id_token": _make_jwt_id_token({"email": "alice@example.com"}),
            },
        )

    ledger = ReceiptLedger(tmp_path / "audit_receipts.jsonl", tmp_path / "keys")
    oauth = GoogleOAuthManager(
        store,
        ledger,
        transport=httpx.MockTransport(handler),
        clock=clock,
        state_ttl_seconds=300.0,
    )

    # Disallowed Gmail write/modify scopes must be rejected before starting authorization
    for forbidden in (
        "https://www.googleapis.com/auth/gmail.modify",
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/gmail.compose",
        "https://mail.google.com/",
    ):
        with pytest.raises(ConnectorConfigError):
            await oauth.start_authorization("alice", scopes=[GOOGLE_CALENDAR_SCOPE, forbidden])

    # 1. Start authorization and verify PKCE + exact scopes (with and without include_email_scope)
    auth = await oauth.start_authorization("alice")
    assert auth["authorization_url"].startswith(GOOGLE_AUTH_URL + "?")
    qs = parse_qs(urlparse(auth["authorization_url"]).query)
    assert qs["response_type"] == ["code"]
    assert qs["access_type"] == ["offline"]
    assert qs["prompt"] == ["consent"]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["state"] == [auth["state"]]
    assert qs["scope"][0].split() == [
        GOOGLE_CALENDAR_SCOPE,
        GOOGLE_TASKS_SCOPE,
        GOOGLE_GMAIL_READONLY_SCOPE,
    ]
    assert "code_verifier" not in auth
    assert "client_secret" not in auth["authorization_url"]

    email_auth = await oauth.start_authorization("alice", include_email_scope=True)
    email_qs = parse_qs(urlparse(email_auth["authorization_url"]).query)
    assert email_qs["scope"][0].split() == [
        GOOGLE_CALENDAR_SCOPE,
        GOOGLE_TASKS_SCOPE,
        GOOGLE_GMAIL_READONLY_SCOPE,
        "openid",
        GOOGLE_USERINFO_EMAIL_SCOPE,
    ]
    assert oauth.discard_state(email_auth["state"]) is True
    assert oauth.discard_state(email_auth["state"]) is False

    # Unified redirect URI trust boundary enforced in store & OAuth manager
    with pytest.raises(ValueError):
        await store.save_oauth_client_config(
            GOOGLE_PROVIDER,
            client_id="client-id-1234567890.apps.googleusercontent.com",
            client_secret="GOCSPX-secret-abc",
            redirect_uri="https://evil.example/cb",
        )
    with pytest.raises(ConnectorConfigError):
        await oauth.start_authorization("alice", redirect_uri="https://evil.example/cb")

    # Unknown state rejected
    with pytest.raises(ConnectorOAuthStateError):
        await oauth.exchange_callback("auth-code", "nonexistent-state", user_id="alice")

    # Wrong user rejected (and consumes state)
    wrong_user_auth = await oauth.start_authorization("alice")
    with pytest.raises(ConnectorOAuthStateError):
        await oauth.exchange_callback("auth-code", wrong_user_auth["state"], user_id="bob")

    # Expired state rejected
    expiring_auth = await oauth.start_authorization("alice")
    clock.advance(301.0)
    with pytest.raises(ConnectorOAuthStateError):
        await oauth.exchange_callback("auth-code", expiring_auth["state"], user_id="alice")

    # Valid exchange succeeds, verifies PKCE verifier matches challenge, and blocks replay
    valid_auth = await oauth.start_authorization("alice")
    valid_qs = parse_qs(urlparse(valid_auth["authorization_url"]).query)
    status = await oauth.exchange_callback("valid-code-xyz", valid_auth["state"], user_id="alice")
    assert status["connected"] is True
    assert status["account_email"] == "alice@example.com"
    assert len(captured_token_requests) == 1
    sent_verifier = captured_token_requests[0]["code_verifier"]
    assert derive_pkce_challenge(sent_verifier) == valid_qs["code_challenge"][0]

    # Replaying the same state MUST fail without calling Google again
    with pytest.raises(ConnectorOAuthStateError):
        await oauth.exchange_callback("valid-code-xyz", valid_auth["state"], user_id="alice")
    assert len(captured_token_requests) == 1

    # Immutable receipt recorded without any secret/token/code leakage
    verified = verify_receipt_chain(tmp_path / "audit_receipts.jsonl")
    assert verified["valid"] is True
    assert verified["verified_receipts"] == 1
    receipt_text = (tmp_path / "audit_receipts.jsonl").read_text(encoding="utf-8")
    for leak in (
        "ya29.fresh-access-token",
        "1//0g-fresh-refresh-token",
        "GOCSPX-secret-abc",
        "valid-code-xyz",
        sent_verifier,
    ):
        assert leak not in receipt_text


async def test_token_exchange_rejects_disallowed_granted_scope(tmp_path: Path) -> None:
    db_path = tmp_path / "ai_agent.db"
    vault = CredentialVault(tmp_path / "keys" / "connector_vault.key")
    store = ExternalConnectorStore(db_path, vault)
    await store.save_oauth_client_config(
        GOOGLE_PROVIDER,
        client_id="client-id-1234567890.apps.googleusercontent.com",
        client_secret="GOCSPX-secret-abc",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": "ya29.bad-scope-token",
                "refresh_token": "1//0g-bad-scope-refresh",
                "expires_in": 3600,
                "scope": "https://www.googleapis.com/auth/gmail.send",
            },
        )

    oauth = GoogleOAuthManager(store, transport=httpx.MockTransport(handler))
    auth = await oauth.start_authorization("owner")
    with pytest.raises(ConnectorConfigError):
        await oauth.exchange_callback("code-1", auth["state"], user_id="owner")
    assert await store.get_token_bundle("owner", GOOGLE_PROVIDER) is None


async def test_authorized_request_one_shot_401_refresh_and_revoked_reconnect(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ai_agent.db"
    vault = CredentialVault(tmp_path / "keys" / "connector_vault.key")
    store = ExternalConnectorStore(db_path, vault)
    ledger = ReceiptLedger(tmp_path / "audit_receipts.jsonl", tmp_path / "keys")
    await store.save_oauth_client_config(
        GOOGLE_PROVIDER,
        client_id="client-id-1234567890.apps.googleusercontent.com",
        client_secret="GOCSPX-secret-refresh-test",
    )

    clock = _FakeClock(1_800_000_000.0)
    await store.upsert_tokens(
        "owner",
        GOOGLE_PROVIDER,
        access_token="ya29.old-access",
        refresh_token="1//0g-original-refresh",
        expires_at="2027-06-01T00:00:00Z",  # not proactively expired yet
        scopes=GOOGLE_CORE_SCOPES,
        account_email="owner@example.com",
    )

    call_log: list[tuple[str, str]] = []

    def handler_401_then_ok(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        auth_header = request.headers.get("Authorization", "")
        call_log.append((url, auth_header))
        if url == GOOGLE_TOKEN_URL:
            form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            assert form["grant_type"] == "refresh_token"
            assert form["refresh_token"] == "1//0g-original-refresh"
            # Google typically omits refresh_token on refresh; existing one must be preserved!
            return httpx.Response(
                200,
                json={
                    "access_token": "ya29.rotated-access-2",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                },
            )
        if auth_header == "Bearer ya29.old-access":
            return httpx.Response(401, json={"error": "invalid_token"})
        if auth_header == "Bearer ya29.rotated-access-2":
            return httpx.Response(200, json={"items": [{"id": "evt-1"}]})
        return httpx.Response(500)

    oauth = GoogleOAuthManager(
        store,
        ledger,
        transport=httpx.MockTransport(handler_401_then_ok),
        clock=clock,
    )

    resp = await oauth.authorized_request(
        "owner",
        "GET",
        "https://www.googleapis.com/calendar/v3/calendars/primary/events",
    )
    assert resp.status_code == 200
    assert resp.json() == {"items": [{"id": "evt-1"}]}
    assert len(call_log) == 3  # 1st API 401 -> 1 refresh -> 2nd API 200

    # Persisted rotated access token + preserved original refresh token
    updated = await store.get_token_bundle("owner", GOOGLE_PROVIDER)
    assert updated is not None
    assert updated.access_token == "ya29.rotated-access-2"
    assert updated.refresh_token == "1//0g-original-refresh"

    # Proactive refresh when token is within skew buffer / expired
    clock.advance(3550.0)  # 50s remaining (< 60s skew)
    proactive_calls: list[str] = []

    def handler_proactive(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        proactive_calls.append(url)
        if url == GOOGLE_TOKEN_URL:
            return httpx.Response(
                200,
                json={
                    "access_token": "ya29.proactive-access-3",
                    "refresh_token": "1//0g-rotated-refresh-3",
                    "expires_in": 3600,
                },
            )
        assert request.headers.get("Authorization") == "Bearer ya29.proactive-access-3"
        return httpx.Response(200, json={"ok": True})

    oauth_proactive = GoogleOAuthManager(
        store,
        ledger,
        transport=httpx.MockTransport(handler_proactive),
        clock=clock,
    )
    resp2 = await oauth_proactive.authorized_request(
        "owner",
        "GET",
        "https://tasks.googleapis.com/tasks/v1/users/@me/lists",
    )
    assert resp2.status_code == 200
    assert proactive_calls == [
        GOOGLE_TOKEN_URL,
        "https://tasks.googleapis.com/tasks/v1/users/@me/lists",
    ]
    rotated = await store.get_token_bundle("owner", GOOGLE_PROVIDER)
    assert rotated is not None
    assert rotated.refresh_token == "1//0g-rotated-refresh-3"

    # Revoked refresh token -> invalid_grant -> marks needs_reconnect + raises reconnect error (no retry loop!)
    revoked_calls: list[str] = []

    def handler_revoked(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        revoked_calls.append(url)
        if url == GOOGLE_TOKEN_URL:
            return httpx.Response(
                400,
                json={
                    "error": "invalid_grant",
                    "error_description": "Token has been expired or revoked.",
                },
            )
        return httpx.Response(401, json={"error": "unauthorized"})

    oauth_revoked = GoogleOAuthManager(
        store,
        ledger,
        transport=httpx.MockTransport(handler_revoked),
        clock=clock,
    )
    with pytest.raises(ConnectorReconnectRequiredError, match="invalid_grant"):
        await oauth_revoked.authorized_request(
            "owner",
            "GET",
            "https://gmail.googleapis.com/gmail/v1/users/me/messages",
        )
    # Exactly 1 API call + 1 refresh attempt (never infinite loop)
    assert revoked_calls == [
        "https://gmail.googleapis.com/gmail/v1/users/me/messages",
        GOOGLE_TOKEN_URL,
    ]
    status_after = await store.get_status("owner", GOOGLE_PROVIDER)
    assert status_after["connected"] is False
    assert status_after["status"] == "needs_reconnect"
    assert "invalid_grant" in status_after["last_error"]

    # Receipt ledger valid and completely free of secrets
    assert verify_receipt_chain(tmp_path / "audit_receipts.jsonl")["valid"] is True
    raw_receipts = (tmp_path / "audit_receipts.jsonl").read_text(encoding="utf-8")
    for secret_val in (
        "ya29.old-access",
        "ya29.rotated-access-2",
        "ya29.proactive-access-3",
        "1//0g-original-refresh",
        "1//0g-rotated-refresh-3",
        "GOCSPX-secret-refresh-test",
    ):
        assert secret_val not in raw_receipts


async def test_authorized_request_persistent_401_after_refresh_stops_after_one_retry(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ai_agent.db"
    vault = CredentialVault(tmp_path / "keys" / "connector_vault.key")
    store = ExternalConnectorStore(db_path, vault)
    await store.save_oauth_client_config(
        GOOGLE_PROVIDER,
        client_id="client-id-1234567890.apps.googleusercontent.com",
        client_secret="GOCSPX-secret-persist-401",
    )
    await store.upsert_tokens(
        "owner",
        GOOGLE_PROVIDER,
        access_token="ya29.token-1",
        refresh_token="1//0g-refresh-1",
        expires_at="2028-01-01T00:00:00Z",
        scopes=GOOGLE_CORE_SCOPES,
    )

    api_hits = 0
    refresh_hits = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_hits, refresh_hits
        if str(request.url) == GOOGLE_TOKEN_URL:
            refresh_hits += 1
            return httpx.Response(200, json={"access_token": "ya29.token-2", "expires_in": 3600})
        api_hits += 1
        return httpx.Response(401, json={"error": "still_unauthorized"})

    oauth = GoogleOAuthManager(store, transport=httpx.MockTransport(handler))
    with pytest.raises(ConnectorReconnectRequiredError):
        await oauth.authorized_request(
            "owner",
            "GET",
            "https://www.googleapis.com/calendar/v3/calendars/primary/events",
        )
    assert refresh_hits == 1
    assert api_hits == 2
    status = await store.get_status("owner", GOOGLE_PROVIDER)
    assert status["status"] == "needs_reconnect"


async def test_cross_user_isolation_and_disconnect_cleanup(tmp_path: Path) -> None:
    db_path = tmp_path / "ai_agent.db"
    vault = CredentialVault(tmp_path / "keys" / "connector_vault.key")
    store = ExternalConnectorStore(db_path, vault)
    ledger = ReceiptLedger(tmp_path / "audit_receipts.jsonl", tmp_path / "keys")
    await store.save_oauth_client_config(
        GOOGLE_PROVIDER,
        client_id="client-id-1234567890.apps.googleusercontent.com",
        client_secret="GOCSPX-secret-isolation",
    )

    await store.upsert_tokens(
        "user_a",
        GOOGLE_PROVIDER,
        access_token="ya29.user-a-secret",
        refresh_token="1//0g-user-a-refresh",
        expires_at="2028-01-01T00:00:00Z",
        scopes=GOOGLE_CORE_SCOPES,
        account_email="a@example.com",
    )
    await store.upsert_tokens(
        "user_b",
        GOOGLE_PROVIDER,
        access_token="ya29.user-b-secret",
        refresh_token="1//0g-user-b-refresh",
        expires_at="2028-01-01T00:00:00Z",
        scopes=GOOGLE_CORE_SCOPES,
        account_email="b@example.com",
    )

    revoked_tokens: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == GOOGLE_REVOKE_URL:
            form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            revoked_tokens.append(form["token"])
            return httpx.Response(200)
        return httpx.Response(200, json={"auth": request.headers.get("Authorization", "")})

    oauth = GoogleOAuthManager(store, ledger, transport=httpx.MockTransport(handler))

    # user_a and user_b each use strictly their own Bearer token
    resp_a = await oauth.authorized_request("user_a", "GET", "https://www.googleapis.com/test")
    resp_b = await oauth.authorized_request("user_b", "GET", "https://www.googleapis.com/test")
    assert resp_a.json() == {"auth": "Bearer ya29.user-a-secret"}
    assert resp_b.json() == {"auth": "Bearer ya29.user-b-secret"}

    # Disconnecting user_a wipes ONLY user_a; user_b remains untouched and connected
    status_a = await oauth.disconnect("user_a", revoke_remote=True)
    assert status_a["connected"] is False
    assert status_a["status"] == "disconnected"
    assert revoked_tokens == ["1//0g-user-a-refresh"]
    assert await store.get_token_bundle("user_a", GOOGLE_PROVIDER) is None

    # user_a cannot refresh or request after disconnect
    with pytest.raises(ConnectorReconnectRequiredError):
        await oauth.refresh_access_token("user_a")
    with pytest.raises(ConnectorReconnectRequiredError):
        await oauth.authorized_request("user_a", "GET", "https://www.googleapis.com/test")

    # user_b is still intact
    bundle_b = await store.get_token_bundle("user_b", GOOGLE_PROVIDER)
    assert bundle_b is not None
    assert bundle_b.access_token == "ya29.user-b-secret"
    assert (await store.get_status("user_b", GOOGLE_PROVIDER))["connected"] is True

    # Disconnect receipt verified and leaks no tokens
    receipts = list_recent_receipts(tmp_path / "audit_receipts.jsonl")
    assert len(receipts) == 1
    assert receipts[0]["tool_name"] == "google_oauth_disconnect"
    assert receipts[0]["user_id"] == "user_a"
    raw_log = (tmp_path / "audit_receipts.jsonl").read_text(encoding="utf-8")
    assert "ya29.user-a-secret" not in raw_log
    assert "1//0g-user-a-refresh" not in raw_log
    assert verify_receipt_chain(tmp_path / "audit_receipts.jsonl")["valid"] is True


async def test_refresh_transient_errors_preserve_connected_status_and_concurrent_401_single_refresh(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ai_agent.db"
    vault = CredentialVault(tmp_path / "keys" / "connector_vault.key")
    store = ExternalConnectorStore(db_path, vault)
    ledger = ReceiptLedger(tmp_path / "audit_receipts.jsonl", tmp_path / "keys")
    await store.save_oauth_client_config(
        GOOGLE_PROVIDER,
        client_id="client-id-1234567890.apps.googleusercontent.com",
        client_secret="GOCSPX-secret-hardened-refresh",
    )
    await store.upsert_tokens(
        "owner",
        GOOGLE_PROVIDER,
        access_token="ya29.stale-concurrent",
        refresh_token="1//0g-refresh-hardened",
        expires_at="2028-01-01T00:00:00Z",
        scopes=GOOGLE_CORE_SCOPES,
    )

    # 1. Transient HTTP 503 during refresh raises ConnectorError (NOT ConnectorReconnectRequiredError)
    #    and leaves status='connected'
    def handler_503(request: httpx.Request) -> httpx.Response:
        if str(request.url) == GOOGLE_TOKEN_URL:
            return httpx.Response(503, json={"error": "temporarily_unavailable"})
        return httpx.Response(401, json={"error": "expired"})

    oauth_503 = GoogleOAuthManager(store, ledger, transport=httpx.MockTransport(handler_503))
    with pytest.raises(ConnectorError) as exc_503:
        await oauth_503.authorized_request("owner", "GET", "https://www.googleapis.com/calendar/v3/test")
    assert not isinstance(exc_503.value, ConnectorReconnectRequiredError)
    assert (await store.get_status("owner", GOOGLE_PROVIDER))["status"] == "connected"

    # 2. Transient network error during refresh also preserves status='connected'
    def handler_net_err(request: httpx.Request) -> httpx.Response:
        if str(request.url) == GOOGLE_TOKEN_URL:
            raise httpx.ConnectError("transient dns blip", request=request)
        return httpx.Response(401, json={"error": "expired"})

    oauth_net = GoogleOAuthManager(store, ledger, transport=httpx.MockTransport(handler_net_err))
    with pytest.raises(ConnectorError) as exc_net:
        await oauth_net.authorized_request("owner", "GET", "https://www.googleapis.com/calendar/v3/test")
    assert not isinstance(exc_net.value, ConnectorReconnectRequiredError)
    assert (await store.get_status("owner", GOOGLE_PROVIDER))["status"] == "connected"

    # 3. Concurrent 401s perform ONLY ONE refresh call to Google /token, and both succeed!
    refresh_count = 0

    async def handler_concurrent(request: httpx.Request) -> httpx.Response:
        nonlocal refresh_count
        if str(request.url) == GOOGLE_TOKEN_URL:
            refresh_count += 1
            await asyncio.sleep(0.03)
            return httpx.Response(
                200,
                json={"access_token": "ya29.rotated-once", "expires_in": 3600},
            )
        if request.headers.get("Authorization") == "Bearer ya29.stale-concurrent":
            return httpx.Response(401, json={"error": "invalid_token"})
        assert request.headers.get("Authorization") == "Bearer ya29.rotated-once"
        return httpx.Response(200, json={"ok": True})

    oauth_conc = GoogleOAuthManager(store, ledger, transport=httpx.MockTransport(handler_concurrent))
    r1, r2 = await asyncio.gather(
        oauth_conc.authorized_request("owner", "GET", "https://www.googleapis.com/calendar/v3/a"),
        oauth_conc.authorized_request("owner", "GET", "https://www.googleapis.com/calendar/v3/b"),
    )
    assert r1.status_code == 200 and r2.status_code == 200
    assert refresh_count == 1

    # 4. Malformed JSON on 200 refresh marks needs_reconnect and records an error Receipt without secrets
    def handler_bad_json(request: httpx.Request) -> httpx.Response:
        if str(request.url) == GOOGLE_TOKEN_URL:
            return httpx.Response(200, content=b"{not-valid-json", headers={"content-type": "application/json"})
        return httpx.Response(401, json={"error": "expired"})

    oauth_bad_json = GoogleOAuthManager(store, ledger, transport=httpx.MockTransport(handler_bad_json))
    with pytest.raises(ConnectorReconnectRequiredError, match="invalid JSON"):
        await oauth_bad_json.authorized_request("owner", "GET", "https://www.googleapis.com/calendar/v3/c")
    bad_status = await store.get_status("owner", GOOGLE_PROVIDER)
    assert bad_status["status"] == "needs_reconnect"
    assert verify_receipt_chain(tmp_path / "audit_receipts.jsonl")["valid"] is True
    receipts = list_recent_receipts(tmp_path / "audit_receipts.jsonl", limit=20)
    assert any(r["tool_name"] == "google_oauth_refresh" and r["outcome"] == "error" for r in receipts)
    raw_receipts = (tmp_path / "audit_receipts.jsonl").read_text(encoding="utf-8")
    for secret in ("ya29.stale-concurrent", "ya29.rotated-once", "1//0g-refresh-hardened", "GOCSPX-secret-hardened-refresh"):
        assert secret not in raw_receipts

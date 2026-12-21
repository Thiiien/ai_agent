from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, NoReturn
from urllib.parse import urlencode

import httpx

from app.connectors.store import (
    GOOGLE_PROVIDER,
    ConnectorTokenBundle,
    ExternalConnectorStore,
    validate_google_redirect_uri,
)
from app.core.config import validate_user_id
from app.core.llm_client import should_trust_proxy_env
from app.security.receipts import ReceiptLedger

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"

GOOGLE_CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar"
GOOGLE_TASKS_SCOPE = "https://www.googleapis.com/auth/tasks"
GOOGLE_GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GOOGLE_USERINFO_EMAIL_SCOPE = "https://www.googleapis.com/auth/userinfo.email"

GOOGLE_CORE_SCOPES: tuple[str, ...] = (
    GOOGLE_CALENDAR_SCOPE,
    GOOGLE_TASKS_SCOPE,
    GOOGLE_GMAIL_READONLY_SCOPE,
)
# Explicit allowlist prevents requesting or accepting any Gmail write/send/modify scope.
GOOGLE_ALLOWED_SCOPES: frozenset[str] = frozenset(
    {
        *GOOGLE_CORE_SCOPES,
        "openid",
        "email",
        GOOGLE_USERINFO_EMAIL_SCOPE,
    }
)

DEFAULT_GOOGLE_REDIRECT_URI = "http://127.0.0.1:8001/api/v1/owner/connectors/google/oauth/callback"
DEFAULT_STATE_TTL_SECONDS = 600.0
DEFAULT_TOKEN_REFRESH_SKEW_SECONDS = 60.0
MAX_PENDING_STATES = 128


class ConnectorError(Exception):
    """Base error for External Connector lifecycle and transport failures."""


class ConnectorConfigError(ConnectorError):
    """Raised when OAuth client configuration, redirect URI, or requested scopes are invalid."""


class ConnectorOAuthStateError(ConnectorError):
    """Raised when an OAuth CSRF state token is missing, unknown, expired, replayed, or wrong-user."""


class ConnectorAuthError(ConnectorError):
    """Raised when OAuth code exchange or Google API authentication fails."""


class ConnectorReconnectRequiredError(ConnectorAuthError):
    """Raised when a User must reconnect Google OAuth (disconnected, revoked, or refresh failed)."""


@dataclass(frozen=True)
class _PendingOAuthState:
    state: str
    user_id: str
    code_verifier: str
    redirect_uri: str
    scopes: tuple[str, ...]
    created_at: float
    expires_at: float


def generate_pkce_verifier() -> str:
    """Generate an RFC 7636 high-entropy code_verifier (86 URL-safe chars, within 43..128)."""
    return secrets.token_urlsafe(64)


def derive_pkce_challenge(code_verifier: str) -> str:
    """Derive RFC 7636 S256 code_challenge = BASE64URL-NOPAD(SHA256(code_verifier))."""
    if not isinstance(code_verifier, str) or not (43 <= len(code_verifier) <= 128):
        raise ValueError("Invalid PKCE code_verifier length: must be 43..128 characters")
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _validate_google_scopes(scopes: Sequence[str]) -> tuple[str, ...]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in scopes:
        scope = str(raw or "").strip()
        if not scope:
            continue
        if scope not in GOOGLE_ALLOWED_SCOPES:
            raise ConnectorConfigError(
                f"Disallowed Google OAuth scope '{scope}'. "
                "Only Calendar, Tasks, strictly read-only Gmail, and optional email identity scopes are permitted."
            )
        if scope not in seen:
            seen.add(scope)
            cleaned.append(scope)
    if not cleaned:
        raise ConnectorConfigError("At least one allowed Google OAuth scope is required")
    return tuple(cleaned)


def _epoch_to_utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_utc_iso_epoch(raw: str) -> float | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _extract_email_from_id_token(id_token: str) -> str:
    parts = str(id_token or "").split(".")
    if len(parts) < 2 or not parts[1]:
        return ""
    payload_b64 = parts[1]
    pad = "=" * ((-len(payload_b64)) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload_b64 + pad)
        claims = json.loads(decoded.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError):
        return ""
    email = claims.get("email") if isinstance(claims, dict) else ""
    return email.strip() if isinstance(email, str) else ""


def _parse_oauth_error(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        err = str(data.get("error") or "").strip()
        desc = str(data.get("error_description") or "").strip()
        if err and desc:
            return f"{err}: {desc}"
        if err:
            return err
    return f"HTTP {response.status_code}"


class GoogleOAuthManager:
    """Per-User Google OAuth 2.0 PKCE/CSRF flow and one-shot auto-refresh HTTP wrapper."""

    def __init__(
        self,
        store: ExternalConnectorStore,
        receipt_ledger: ReceiptLedger | None = None,
        *,
        default_redirect_uri: str = DEFAULT_GOOGLE_REDIRECT_URI,
        state_ttl_seconds: float = DEFAULT_STATE_TTL_SECONDS,
        token_refresh_skew_seconds: float = DEFAULT_TOKEN_REFRESH_SKEW_SECONDS,
        http_client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.store = store
        self.receipt_ledger = receipt_ledger
        self.default_redirect_uri = default_redirect_uri
        self.state_ttl_seconds = float(state_ttl_seconds)
        self.token_refresh_skew_seconds = float(token_refresh_skew_seconds)
        self._http_client = http_client
        self._transport = transport
        self._clock = clock or time.time
        self._pending_states: dict[str, _PendingOAuthState] = {}
        self._refresh_locks: dict[str, asyncio.Lock] = {}

    def _now(self) -> float:
        return float(self._clock())

    def _get_refresh_lock(self, user_id: str) -> asyncio.Lock:
        lock = self._refresh_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._refresh_locks[user_id] = lock
        return lock

    def _prune_expired_states(self, now: float) -> None:
        expired = [k for k, v in self._pending_states.items() if now >= v.expires_at]
        for key in expired:
            self._pending_states.pop(key, None)

    def discard_state(self, state: str) -> bool:
        """Consume and discard a pending OAuth state if present."""
        clean_state = str(state or "").strip()
        if not clean_state:
            return False
        return self._pending_states.pop(clean_state, None) is not None

    @asynccontextmanager
    async def _client_for(self, url: str, *, timeout: float = 15.0):
        if self._http_client is not None:
            yield self._http_client
            return
        trust_env = False if self._transport is not None else should_trust_proxy_env(url)
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0)),
            transport=self._transport,
            trust_env=trust_env,
        ) as client:
            yield client

    async def _record_receipt(
        self,
        *,
        user_id: str,
        session_id: str,
        tool_name: str,
        outcome: str,
        args_obj: Mapping[str, Any],
        result_obj: Mapping[str, Any],
        risk_tier: str = "medium",
    ) -> None:
        if self.receipt_ledger is None:
            return
        await self.receipt_ledger.append_receipt(
            receipt_type="owner.admin.v1",
            user_id=user_id,
            session_id=session_id,
            tool_name=tool_name,
            risk_tier=risk_tier,
            outcome=outcome,  # type: ignore[arg-type]
            args_obj=dict(args_obj),
            result_obj=dict(result_obj),
        )

    async def start_authorization(
        self,
        user_id: str,
        redirect_uri: str | None = None,
        *,
        scopes: Sequence[str] | None = None,
        include_email_scope: bool = False,
    ) -> dict[str, Any]:
        clean_user = validate_user_id(user_id)
        client_cfg = await self.store.get_oauth_client_config(GOOGLE_PROVIDER)
        if client_cfg is None:
            raise ConnectorConfigError(
                "Google OAuth client credentials are not configured. "
                "Save a Client ID and Client Secret first."
            )

        resolved_redirect = (
            str(redirect_uri or "").strip()
            or client_cfg.redirect_uri
            or self.default_redirect_uri
        )
        allowed_uri = (
            self.store.settings.google_oauth_redirect_uri
            if self.store.settings is not None
            else None
        )
        try:
            resolved_redirect = validate_google_redirect_uri(
                resolved_redirect,
                allowed_configured_uri=allowed_uri,
            )
        except ValueError as exc:
            raise ConnectorConfigError(str(exc)) from exc
        if not resolved_redirect:
            raise ConnectorConfigError("Google OAuth redirect_uri must not be empty")

        requested_scopes = (
            list(scopes)
            if scopes is not None
            else (
                [*GOOGLE_CORE_SCOPES, "openid", GOOGLE_USERINFO_EMAIL_SCOPE]
                if include_email_scope
                else list(GOOGLE_CORE_SCOPES)
            )
        )
        validated_scopes = _validate_google_scopes(requested_scopes)

        now = self._now()
        self._prune_expired_states(now)
        while len(self._pending_states) >= MAX_PENDING_STATES:
            oldest_key = min(
                self._pending_states,
                key=lambda k: self._pending_states[k].created_at,
            )
            self._pending_states.pop(oldest_key, None)

        code_verifier = generate_pkce_verifier()
        code_challenge = derive_pkce_challenge(code_verifier)
        state = secrets.token_urlsafe(32)
        expires_at = now + self.state_ttl_seconds
        self._pending_states[state] = _PendingOAuthState(
            state=state,
            user_id=clean_user,
            code_verifier=code_verifier,
            redirect_uri=resolved_redirect,
            scopes=validated_scopes,
            created_at=now,
            expires_at=expires_at,
        )

        params = {
            "client_id": client_cfg.client_id,
            "redirect_uri": resolved_redirect,
            "response_type": "code",
            "scope": " ".join(validated_scopes),
            "access_type": "offline",
            "prompt": "consent",
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
        return {
            "provider": GOOGLE_PROVIDER,
            "user_id": clean_user,
            "authorization_url": f"{GOOGLE_AUTH_URL}?{urlencode(params)}",
            "state": state,
            "redirect_uri": resolved_redirect,
            "scopes": list(validated_scopes),
            "expires_at": _epoch_to_utc_iso(expires_at),
        }

    async def exchange_callback(
        self,
        code: str,
        state: str,
        user_id: str | None = None,
        *,
        session_id: str = "oauth",
    ) -> dict[str, Any]:
        clean_code = str(code or "").strip()
        clean_state = str(state or "").strip()
        if not clean_state:
            raise ConnectorOAuthStateError("Missing OAuth state parameter")

        # Always consume pending state on lookup so replays cannot succeed.
        pending = self._pending_states.pop(clean_state, None)
        if pending is None:
            raise ConnectorOAuthStateError("Unknown or already-used OAuth state")

        now = self._now()
        if now >= pending.expires_at:
            raise ConnectorOAuthStateError("OAuth state has expired; restart authorization")

        if user_id is not None:
            clean_expected_user = validate_user_id(user_id)
            if pending.user_id != clean_expected_user:
                raise ConnectorOAuthStateError("OAuth state does not belong to the active user")

        if not clean_code:
            raise ConnectorAuthError("Missing OAuth authorization code")

        client_cfg = await self.store.get_oauth_client_config(GOOGLE_PROVIDER)
        if client_cfg is None:
            raise ConnectorConfigError("Google OAuth client credentials are not configured")

        form_data = {
            "grant_type": "authorization_code",
            "code": clean_code,
            "client_id": client_cfg.client_id,
            "client_secret": client_cfg.client_secret,
            "redirect_uri": pending.redirect_uri,
            "code_verifier": pending.code_verifier,
        }

        try:
            async with self._client_for(GOOGLE_TOKEN_URL) as client:
                response = await client.post(GOOGLE_TOKEN_URL, data=form_data)
        except httpx.HTTPError as exc:
            await self._record_receipt(
                user_id=pending.user_id,
                session_id=session_id,
                tool_name="google_oauth_connect",
                outcome="error",
                args_obj={"provider": GOOGLE_PROVIDER},
                result_obj={"error": f"network_error: {type(exc).__name__}"},
            )
            raise ConnectorAuthError(f"Failed to contact Google token endpoint: {exc}") from exc

        if response.status_code != 200:
            err_msg = _parse_oauth_error(response)
            await self._record_receipt(
                user_id=pending.user_id,
                session_id=session_id,
                tool_name="google_oauth_connect",
                outcome="error",
                args_obj={"provider": GOOGLE_PROVIDER},
                result_obj={"error": err_msg, "status_code": response.status_code},
            )
            raise ConnectorAuthError(f"Google OAuth token exchange failed: {err_msg}")

        try:
            token_data = response.json()
        except ValueError as exc:
            raise ConnectorAuthError("Google token endpoint returned invalid JSON") from exc

        if not isinstance(token_data, dict):
            raise ConnectorAuthError("Google token endpoint returned unexpected payload")

        access_token = str(token_data.get("access_token") or "").strip()
        if not access_token:
            raise ConnectorAuthError("Google token response omitted access_token")

        refresh_token = str(token_data.get("refresh_token") or "").strip()
        if not refresh_token:
            existing = await self.store.get_token_bundle(pending.user_id, GOOGLE_PROVIDER)
            if existing is not None:
                refresh_token = existing.refresh_token

        raw_scope_str = str(token_data.get("scope") or "").strip()
        granted_scopes = (
            _validate_google_scopes(raw_scope_str.split())
            if raw_scope_str
            else pending.scopes
        )

        expires_in = token_data.get("expires_in")
        expires_at = ""
        if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool) and expires_in > 0:
            expires_at = _epoch_to_utc_iso(self._now() + float(expires_in))

        account_email = _extract_email_from_id_token(str(token_data.get("id_token") or ""))
        token_type = str(token_data.get("token_type") or "Bearer").strip() or "Bearer"

        status_meta = await self.store.upsert_tokens(
            pending.user_id,
            GOOGLE_PROVIDER,
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            scopes=granted_scopes,
            account_email=account_email,
            token_type=token_type,
            status="connected",
            last_error="",
        )
        await self._record_receipt(
            user_id=pending.user_id,
            session_id=session_id,
            tool_name="google_oauth_connect",
            outcome="executed",
            args_obj={"provider": GOOGLE_PROVIDER, "scopes": list(granted_scopes)},
            result_obj={
                "connected": True,
                "account_email": account_email,
                "has_refresh_token": bool(refresh_token),
                "token_expires_at": expires_at,
            },
        )
        return status_meta

    async def _fail_refresh(
        self,
        user_id: str,
        *,
        session_id: str,
        last_error: str,
        receipt_result: Mapping[str, Any],
        exc_message: str,
        cause: BaseException | None = None,
    ) -> NoReturn:
        await self.store.mark_status(
            user_id,
            GOOGLE_PROVIDER,
            status="needs_reconnect",
            last_error=last_error,
        )
        await self._record_receipt(
            user_id=user_id,
            session_id=session_id,
            tool_name="google_oauth_refresh",
            outcome="error",
            args_obj={"provider": GOOGLE_PROVIDER},
            result_obj={**receipt_result, "status": "needs_reconnect"},
        )
        if cause is not None:
            raise ConnectorReconnectRequiredError(exc_message) from cause
        raise ConnectorReconnectRequiredError(exc_message)

    async def refresh_access_token(
        self,
        user_id: str,
        *,
        failed_access_token: str | None = None,
        session_id: str = "oauth",
    ) -> ConnectorTokenBundle:
        clean_user = validate_user_id(user_id)
        async with self._get_refresh_lock(clean_user):
            bundle = await self.store.get_token_bundle(clean_user, GOOGLE_PROVIDER)
            if bundle is None or bundle.status == "disconnected":
                raise ConnectorReconnectRequiredError(
                    "Google connector is not connected for this user. Please reconnect Google OAuth."
                )
            if bundle.status == "needs_reconnect":
                raise ConnectorReconnectRequiredError(
                    bundle.last_error
                    or "Google connector requires re-authorization. Please reconnect Google OAuth."
                )
            if failed_access_token is not None:
                if bundle.access_token != failed_access_token:
                    return bundle
            elif not self._is_token_expiring(bundle):
                return bundle
            if not bundle.refresh_token:
                await self._fail_refresh(
                    clean_user,
                    session_id=session_id,
                    last_error="Missing refresh token; reconnect Google OAuth required.",
                    receipt_result={"error": "missing_refresh_token"},
                    exc_message="Stored Google credentials do not include a refresh token. Please reconnect Google OAuth.",
                )

            client_cfg = await self.store.get_oauth_client_config(GOOGLE_PROVIDER)
            if client_cfg is None:
                raise ConnectorConfigError("Google OAuth client credentials are not configured")

            form_data = {
                "grant_type": "refresh_token",
                "refresh_token": bundle.refresh_token,
                "client_id": client_cfg.client_id,
                "client_secret": client_cfg.client_secret,
            }

            try:
                async with self._client_for(GOOGLE_TOKEN_URL) as client:
                    response = await client.post(GOOGLE_TOKEN_URL, data=form_data)
            except httpx.HTTPError as exc:
                await self._record_receipt(
                    user_id=clean_user,
                    session_id=session_id,
                    tool_name="google_oauth_refresh",
                    outcome="error",
                    args_obj={"provider": GOOGLE_PROVIDER},
                    result_obj={
                        "error": f"network_error: {type(exc).__name__}",
                        "transient": True,
                    },
                )
                raise ConnectorError(
                    f"Transient network error refreshing Google OAuth token: {type(exc).__name__}"
                ) from exc

            if response.status_code >= 500:
                err_msg = _parse_oauth_error(response)
                await self._record_receipt(
                    user_id=clean_user,
                    session_id=session_id,
                    tool_name="google_oauth_refresh",
                    outcome="error",
                    args_obj={"provider": GOOGLE_PROVIDER},
                    result_obj={
                        "error": err_msg,
                        "status_code": response.status_code,
                        "transient": True,
                    },
                )
                raise ConnectorError(
                    f"Transient Google OAuth server error during token refresh ({err_msg})."
                )

            if response.status_code != 200:
                err_msg = _parse_oauth_error(response)
                await self._fail_refresh(
                    clean_user,
                    session_id=session_id,
                    last_error=f"Google token refresh failed ({err_msg}). Please reconnect.",
                    receipt_result={"error": err_msg, "status_code": response.status_code},
                    exc_message=f"Google OAuth refresh failed ({err_msg}). Please reconnect Google OAuth.",
                )

            try:
                token_data = response.json()
            except ValueError as exc:
                await self._fail_refresh(
                    clean_user,
                    session_id=session_id,
                    last_error="Google token refresh returned invalid JSON. Please reconnect.",
                    receipt_result={"error": "invalid_json"},
                    exc_message="Google token refresh returned invalid JSON. Please reconnect Google OAuth.",
                    cause=exc,
                )

            new_access = str(token_data.get("access_token") or "").strip() if isinstance(token_data, dict) else ""
            if not new_access:
                await self._fail_refresh(
                    clean_user,
                    session_id=session_id,
                    last_error="Google token refresh omitted access_token.",
                    receipt_result={"error": "missing_access_token"},
                    exc_message="Google token refresh did not return an access token. Please reconnect Google OAuth.",
                )

            rotated_refresh = str(token_data.get("refresh_token") or "").strip() or bundle.refresh_token
            raw_scope_str = str(token_data.get("scope") or "").strip()
            scopes = _validate_google_scopes(raw_scope_str.split()) if raw_scope_str else bundle.scopes
            expires_in = token_data.get("expires_in")
            new_expires_at = (
                _epoch_to_utc_iso(self._now() + float(expires_in))
                if isinstance(expires_in, (int, float))
                and not isinstance(expires_in, bool)
                and expires_in > 0
                else bundle.expires_at
            )
            token_type = str(token_data.get("token_type") or bundle.token_type or "Bearer").strip() or "Bearer"

            await self.store.upsert_tokens(
                clean_user,
                GOOGLE_PROVIDER,
                access_token=new_access,
                refresh_token=rotated_refresh,
                expires_at=new_expires_at,
                scopes=scopes,
                account_email=bundle.account_email,
                token_type=token_type,
                status="connected",
                last_error="",
            )
            await self._record_receipt(
                user_id=clean_user,
                session_id=session_id,
                tool_name="google_oauth_refresh",
                outcome="executed",
                args_obj={"provider": GOOGLE_PROVIDER},
                result_obj={"status": "connected", "token_expires_at": new_expires_at},
                risk_tier="low",
            )
            refreshed = await self.store.get_token_bundle(clean_user, GOOGLE_PROVIDER)
            assert refreshed is not None
            return refreshed

    def _is_token_expiring(self, bundle: ConnectorTokenBundle) -> bool:
        exp_epoch = _parse_utc_iso_epoch(bundle.expires_at)
        if exp_epoch is None:
            return False
        return (self._now() + self.token_refresh_skew_seconds) >= exp_epoch

    async def authorized_request(
        self,
        user_id: str,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | Sequence[tuple[str, str]] | None = None,
        json_body: Any | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 15.0,
        session_id: str = "oauth",
    ) -> httpx.Response:
        clean_user = validate_user_id(user_id)
        bundle = await self.store.get_token_bundle(clean_user, GOOGLE_PROVIDER)
        if bundle is None or bundle.status == "disconnected":
            raise ConnectorReconnectRequiredError(
                "Google connector is not connected for this user. Please connect Google OAuth."
            )
        if bundle.status == "needs_reconnect":
            raise ConnectorReconnectRequiredError(
                bundle.last_error or "Google connector requires re-authorization. Please reconnect Google OAuth."
            )

        refreshed = False
        if self._is_token_expiring(bundle):
            bundle = await self.refresh_access_token(clean_user, session_id=session_id)
            refreshed = True

        async def _send(token_bundle: ConnectorTokenBundle) -> httpx.Response:
            req_headers = dict(headers or {})
            req_headers["Authorization"] = f"{token_bundle.token_type} {token_bundle.access_token}"
            async with self._client_for(url, timeout=timeout) as client:
                return await client.request(
                    method=method.upper(),
                    url=url,
                    params=params,
                    json=json_body,
                    headers=req_headers,
                )

        response = await _send(bundle)
        if response.status_code != 401:
            return response

        if not refreshed:
            bundle = await self.refresh_access_token(
                clean_user,
                failed_access_token=bundle.access_token,
                session_id=session_id,
            )
            response = await _send(bundle)
            if response.status_code != 401:
                return response

        await self._fail_refresh(
            clean_user,
            session_id=session_id,
            last_error="Google API rejected access token after refresh (HTTP 401). Please reconnect.",
            receipt_result={"error": "unauthorized_after_refresh"},
            exc_message="Google API rejected the refreshed access token (HTTP 401). Please reconnect Google OAuth.",
        )

    async def disconnect(
        self,
        user_id: str,
        revoke_remote: bool = False,
        *,
        session_id: str = "oauth",
    ) -> dict[str, Any]:
        clean_user = validate_user_id(user_id)
        remote_revoked = False
        if revoke_remote:
            bundle = await self.store.get_token_bundle(clean_user, GOOGLE_PROVIDER)
            token_to_revoke = (
                (bundle.refresh_token or bundle.access_token) if bundle is not None else ""
            )
            if token_to_revoke:
                try:
                    async with self._client_for(GOOGLE_REVOKE_URL, timeout=6.0) as client:
                        resp = await client.post(
                            GOOGLE_REVOKE_URL,
                            data={"token": token_to_revoke},
                        )
                        remote_revoked = resp.status_code == 200
                except httpx.HTTPError:
                    remote_revoked = False

        # Purge any in-flight OAuth state belonging strictly to this user.
        for key, pending in list(self._pending_states.items()):
            if pending.user_id == clean_user:
                self._pending_states.pop(key, None)

        removed = await self.store.disconnect(clean_user, GOOGLE_PROVIDER)
        await self._record_receipt(
            user_id=clean_user,
            session_id=session_id,
            tool_name="google_oauth_disconnect",
            outcome="executed",
            args_obj={"provider": GOOGLE_PROVIDER, "revoke_remote": revoke_remote},
            result_obj={
                "disconnected": True,
                "removed": removed,
                "remote_revoked": remote_revoked,
            },
        )
        return await self.store.get_status(clean_user, GOOGLE_PROVIDER)

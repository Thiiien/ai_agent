from __future__ import annotations

import functools
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.connectors.vault import CredentialVault
from app.core.config import Settings, is_loopback_host, validate_user_id
from app.memory.db import connect_db, init_db, run_db
from app.security.secret_guard import redact_inline_secrets

GOOGLE_PROVIDER = "google"
VALID_PROVIDERS: frozenset[str] = frozenset({GOOGLE_PROVIDER})
VALID_CONNECTOR_STATUSES: frozenset[str] = frozenset({"connected", "disconnected", "needs_reconnect"})
MAX_LAST_ERROR_CHARS = 300


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _validate_provider(provider: str) -> str:
    clean = str(provider or "").strip().lower()
    if clean not in VALID_PROVIDERS:
        allowed = ", ".join(sorted(VALID_PROVIDERS))
        raise ValueError(f"Unsupported external connector provider '{provider}': expected {allowed}")
    return clean


def _validate_status(status: str) -> str:
    clean = str(status or "").strip().lower()
    if clean not in VALID_CONNECTOR_STATUSES:
        allowed = ", ".join(sorted(VALID_CONNECTOR_STATUSES))
        raise ValueError(f"Invalid connector status '{status}': expected {allowed}")
    return clean


def _clean_scopes(scopes: Sequence[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in scopes:
        item = str(raw or "").strip()
        if item and item not in seen:
            seen.add(item)
            cleaned.append(item)
    return cleaned


def _sanitize_error_message(message: str) -> str:
    clean = " ".join(redact_inline_secrets(str(message or "")).split()).strip()
    if len(clean) > MAX_LAST_ERROR_CHARS:
        return clean[: MAX_LAST_ERROR_CHARS - 3].rstrip() + "..."
    return clean


def mask_client_id(client_id: str) -> str:
    clean = str(client_id or "").strip()
    if not clean:
        return ""
    if len(clean) <= 12:
        return "***"
    return f"{clean[:6]}...{clean[-6:]}"


def validate_google_redirect_uri(
    redirect_uri: str,
    *,
    allowed_configured_uri: str | None = None,
) -> str:
    """Validate Google OAuth redirect_uri: http(s), no userinfo/fragment, loopback unless explicitly configured."""
    uri = str(redirect_uri or "").strip()
    if not uri:
        return ""
    parsed = urlparse(uri)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("redirect_uri must be a valid http:// or https:// URL")
    if parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise ValueError("redirect_uri must not contain credentials or URL fragments")
    configured = str(allowed_configured_uri or "").strip()
    if configured and uri == configured:
        return uri
    if is_loopback_host(parsed.hostname) and parsed.hostname.lower() != "testclient":
        return uri
    raise ValueError(
        "redirect_uri must target a loopback address (127.0.0.1, localhost, or [::1]) "
        "unless explicitly configured via GOOGLE_OAUTH_REDIRECT_URI"
    )


@dataclass(frozen=True)
class OAuthClientConfig:
    provider: str
    client_id: str
    client_secret: str
    redirect_uri: str = ""
    source: str = "store"

    def __repr__(self) -> str:
        return (
            f"OAuthClientConfig(provider={self.provider!r}, "
            f"client_id={mask_client_id(self.client_id)!r}, "
            f"client_secret='***', redirect_uri={self.redirect_uri!r}, source={self.source!r})"
        )


@dataclass(frozen=True)
class ConnectorTokenBundle:
    user_id: str
    provider: str
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"
    expires_at: str = ""
    scopes: tuple[str, ...] = ()
    account_email: str = ""
    status: str = "connected"
    connected_at: str = ""
    updated_at: str = ""
    last_error: str = ""

    def __repr__(self) -> str:
        return (
            f"ConnectorTokenBundle(user_id={self.user_id!r}, provider={self.provider!r}, "
            f"access_token='***', refresh_token='***', expires_at={self.expires_at!r}, "
            f"status={self.status!r}, account_email={self.account_email!r})"
        )


class ExternalConnectorStore:
    """SQLite store for encrypted OAuth client configs and per-User External Connector credentials."""

    def __init__(
        self,
        db_path: Path,
        vault: CredentialVault,
        settings: Settings | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.vault = vault
        self.settings = settings
        self._db_initialized = False

    def _ensure_db(self) -> None:
        if not self._db_initialized:
            init_db(self.db_path)
            self._db_initialized = True

    def save_oauth_client_config_sync(
        self,
        provider: str,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str = "",
    ) -> dict[str, Any]:
        clean_provider = _validate_provider(provider)
        clean_id = str(client_id or "").strip()
        clean_secret = str(client_secret or "").strip()
        if not clean_id:
            raise ValueError("OAuth client_id must not be empty")
        if not clean_secret:
            raise ValueError("OAuth client_secret must not be empty")
        allowed_uri = self.settings.google_oauth_redirect_uri if self.settings is not None else None
        clean_redirect = validate_google_redirect_uri(
            redirect_uri,
            allowed_configured_uri=allowed_uri,
        )

        encrypted = self.vault.encrypt_json(
            {
                "client_id": clean_id,
                "client_secret": clean_secret,
                "redirect_uri": clean_redirect,
            }
        )
        now = _utc_now_iso()
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO oauth_client_configs (provider, encrypted_config, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    encrypted_config = excluded.encrypted_config,
                    updated_at = excluded.updated_at
                """,
                (clean_provider, encrypted, now),
            )
            conn.commit()
        return {
            "provider": clean_provider,
            "client_configured": True,
            "client_id_hint": mask_client_id(clean_id),
            "client_source": "store",
            "redirect_uri": clean_redirect,
            "updated_at": now,
        }

    async def save_oauth_client_config(
        self,
        provider: str,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str = "",
    ) -> dict[str, Any]:
        return await run_db(
            functools.partial(
                self.save_oauth_client_config_sync,
                provider,
                client_id=client_id,
                client_secret=client_secret,
                redirect_uri=redirect_uri,
            )
        )

    def delete_oauth_client_config_sync(self, provider: str) -> bool:
        clean_provider = _validate_provider(provider)
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            cur = conn.execute(
                "DELETE FROM oauth_client_configs WHERE provider = ?",
                (clean_provider,),
            )
            conn.commit()
            return cur.rowcount > 0

    async def delete_oauth_client_config(self, provider: str) -> bool:
        return await run_db(self.delete_oauth_client_config_sync, provider)

    def get_oauth_client_config_sync(self, provider: str) -> OAuthClientConfig | None:
        clean_provider = _validate_provider(provider)
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            row = conn.execute(
                "SELECT encrypted_config FROM oauth_client_configs WHERE provider = ?",
                (clean_provider,),
            ).fetchone()
        if row is not None and str(row["encrypted_config"] or ""):
            payload = self.vault.decrypt_json(str(row["encrypted_config"]))
            cid = str(payload.get("client_id") or "").strip()
            secret = str(payload.get("client_secret") or "").strip()
            redirect = str(payload.get("redirect_uri") or "").strip()
            if not redirect and clean_provider == GOOGLE_PROVIDER and self.settings is not None:
                redirect = self.settings.google_oauth_redirect_uri.strip()
            if cid and secret:
                return OAuthClientConfig(
                    provider=clean_provider,
                    client_id=cid,
                    client_secret=secret,
                    redirect_uri=redirect,
                    source="store",
                )
        if clean_provider == GOOGLE_PROVIDER and self.settings is not None:
            env_id = self.settings.google_oauth_client_id.strip()
            env_secret = self.settings.google_oauth_client_secret.strip()
            if env_id and env_secret:
                return OAuthClientConfig(
                    provider=clean_provider,
                    client_id=env_id,
                    client_secret=env_secret,
                    redirect_uri=self.settings.google_oauth_redirect_uri.strip(),
                    source="env",
                )
        return None

    async def get_oauth_client_config(self, provider: str) -> OAuthClientConfig | None:
        return await run_db(self.get_oauth_client_config_sync, provider)

    def upsert_tokens_sync(
        self,
        user_id: str,
        provider: str,
        *,
        access_token: str,
        refresh_token: str = "",
        expires_at: str = "",
        scopes: Sequence[str] = (),
        account_email: str = "",
        token_type: str = "Bearer",
        status: str = "connected",
        last_error: str = "",
    ) -> dict[str, Any]:
        clean_user = validate_user_id(user_id)
        clean_provider = _validate_provider(provider)
        clean_status = _validate_status(status)
        clean_access = str(access_token or "").strip()
        if not clean_access:
            raise ValueError("OAuth access_token must not be empty")
        clean_refresh = str(refresh_token or "").strip()
        clean_email = str(account_email or "").strip()
        clean_expires = str(expires_at or "").strip()
        clean_token_type = str(token_type or "Bearer").strip() or "Bearer"
        clean_scopes = _clean_scopes(scopes)
        clean_error = _sanitize_error_message(last_error)

        encrypted = self.vault.encrypt_json(
            {
                "access_token": clean_access,
                "refresh_token": clean_refresh,
                "token_type": clean_token_type,
                "expires_at": clean_expires,
                "scopes": clean_scopes,
                "account_email": clean_email,
            }
        )
        now = _utc_now_iso()
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            existing = conn.execute(
                "SELECT connected_at FROM external_connectors WHERE user_id = ? AND provider = ?",
                (clean_user, clean_provider),
            ).fetchone()
            connected_at = (
                str(existing["connected_at"])
                if existing is not None and str(existing["connected_at"] or "")
                else now
            )
            conn.execute(
                """
                INSERT INTO external_connectors (
                    user_id, provider, account_email, scopes_json, encrypted_tokens,
                    token_expires_at, status, connected_at, updated_at, last_error
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, provider) DO UPDATE SET
                    account_email = excluded.account_email,
                    scopes_json = excluded.scopes_json,
                    encrypted_tokens = excluded.encrypted_tokens,
                    token_expires_at = excluded.token_expires_at,
                    status = excluded.status,
                    connected_at = excluded.connected_at,
                    updated_at = excluded.updated_at,
                    last_error = excluded.last_error
                """,
                (
                    clean_user,
                    clean_provider,
                    clean_email,
                    json.dumps(clean_scopes, ensure_ascii=False),
                    encrypted,
                    clean_expires,
                    clean_status,
                    connected_at,
                    now,
                    clean_error,
                ),
            )
            conn.commit()
        return self.get_status_sync(clean_user, clean_provider)

    async def upsert_tokens(
        self,
        user_id: str,
        provider: str,
        *,
        access_token: str,
        refresh_token: str = "",
        expires_at: str = "",
        scopes: Sequence[str] = (),
        account_email: str = "",
        token_type: str = "Bearer",
        status: str = "connected",
        last_error: str = "",
    ) -> dict[str, Any]:
        return await run_db(
            functools.partial(
                self.upsert_tokens_sync,
                user_id,
                provider,
                access_token=access_token,
                refresh_token=refresh_token,
                expires_at=expires_at,
                scopes=scopes,
                account_email=account_email,
                token_type=token_type,
                status=status,
                last_error=last_error,
            )
        )

    def get_token_bundle_sync(
        self,
        user_id: str,
        provider: str,
    ) -> ConnectorTokenBundle | None:
        clean_user = validate_user_id(user_id)
        clean_provider = _validate_provider(provider)
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT user_id, provider, account_email, scopes_json, encrypted_tokens,
                       token_expires_at, status, connected_at, updated_at, last_error
                FROM external_connectors
                WHERE user_id = ? AND provider = ?
                """,
                (clean_user, clean_provider),
            ).fetchone()
        if row is None or not str(row["encrypted_tokens"] or ""):
            return None
        payload = self.vault.decrypt_json(str(row["encrypted_tokens"]))
        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            return None
        raw_scopes = payload.get("scopes")
        if not isinstance(raw_scopes, list):
            try:
                raw_scopes = json.loads(str(row["scopes_json"] or "[]"))
            except json.JSONDecodeError:
                raw_scopes = []
        return ConnectorTokenBundle(
            user_id=clean_user,
            provider=clean_provider,
            access_token=access_token,
            refresh_token=str(payload.get("refresh_token") or "").strip(),
            token_type=str(payload.get("token_type") or "Bearer").strip() or "Bearer",
            expires_at=str(payload.get("expires_at") or row["token_expires_at"] or "").strip(),
            scopes=tuple(_clean_scopes(raw_scopes if isinstance(raw_scopes, list) else [])),
            account_email=str(payload.get("account_email") or row["account_email"] or "").strip(),
            status=str(row["status"] or "connected"),
            connected_at=str(row["connected_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
            last_error=str(row["last_error"] or ""),
        )

    async def get_token_bundle(
        self,
        user_id: str,
        provider: str,
    ) -> ConnectorTokenBundle | None:
        return await run_db(self.get_token_bundle_sync, user_id, provider)

    def mark_status_sync(
        self,
        user_id: str,
        provider: str,
        *,
        status: str,
        last_error: str = "",
    ) -> dict[str, Any]:
        clean_user = validate_user_id(user_id)
        clean_provider = _validate_provider(provider)
        clean_status = _validate_status(status)
        clean_error = _sanitize_error_message(last_error)
        now = _utc_now_iso()
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            conn.execute(
                """
                UPDATE external_connectors
                SET status = ?, last_error = ?, updated_at = ?
                WHERE user_id = ? AND provider = ?
                """,
                (clean_status, clean_error, now, clean_user, clean_provider),
            )
            conn.commit()
        return self.get_status_sync(clean_user, clean_provider)

    async def mark_status(
        self,
        user_id: str,
        provider: str,
        *,
        status: str,
        last_error: str = "",
    ) -> dict[str, Any]:
        return await run_db(
            functools.partial(
                self.mark_status_sync,
                user_id,
                provider,
                status=status,
                last_error=last_error,
            )
        )

    def get_status_sync(self, user_id: str, provider: str) -> dict[str, Any]:
        clean_user = validate_user_id(user_id)
        clean_provider = _validate_provider(provider)
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT account_email, scopes_json, encrypted_tokens,
                       token_expires_at, status, connected_at, updated_at, last_error
                FROM external_connectors
                WHERE user_id = ? AND provider = ?
                """,
                (clean_user, clean_provider),
            ).fetchone()
        client_cfg = self.get_oauth_client_config_sync(clean_provider)
        result: dict[str, Any] = {
            "provider": clean_provider,
            "user_id": clean_user,
            "connected": False,
            "status": "disconnected",
            "account_email": "",
            "scopes": [],
            "token_expires_at": "",
            "connected_at": "",
            "updated_at": "",
            "last_error": "",
            "client_configured": client_cfg is not None,
            "client_id_hint": mask_client_id(client_cfg.client_id) if client_cfg else "",
            "client_source": client_cfg.source if client_cfg else "",
            "redirect_uri": client_cfg.redirect_uri if client_cfg else "",
        }
        if row is None:
            return result
        try:
            raw_scopes = json.loads(str(row["scopes_json"] or "[]"))
        except json.JSONDecodeError:
            raw_scopes = []
        status = str(row["status"] or "disconnected")
        has_tokens = bool(str(row["encrypted_tokens"] or "").strip())
        result.update(
            {
                "connected": status == "connected" and has_tokens,
                "status": status,
                "account_email": str(row["account_email"] or ""),
                "scopes": _clean_scopes(raw_scopes if isinstance(raw_scopes, list) else []),
                "token_expires_at": str(row["token_expires_at"] or ""),
                "connected_at": str(row["connected_at"] or ""),
                "updated_at": str(row["updated_at"] or ""),
                "last_error": str(row["last_error"] or ""),
            }
        )
        return result

    async def get_status(self, user_id: str, provider: str) -> dict[str, Any]:
        return await run_db(self.get_status_sync, user_id, provider)

    def disconnect_sync(self, user_id: str, provider: str) -> bool:
        clean_user = validate_user_id(user_id)
        clean_provider = _validate_provider(provider)
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            cur = conn.execute(
                "DELETE FROM external_connectors WHERE user_id = ? AND provider = ?",
                (clean_user, clean_provider),
            )
            conn.commit()
            return cur.rowcount > 0

    async def disconnect(self, user_id: str, provider: str) -> bool:
        return await run_db(self.disconnect_sync, user_id, provider)

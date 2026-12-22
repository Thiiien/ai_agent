from __future__ import annotations

import functools
import hashlib
import hmac
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.core.config import validate_user_id
from app.desktop.guards import sanitize_desktop_text
from app.memory.db import connect_db, init_db, run_db
from app.security.access_policy import OWNER_USER_ID

NODE_ID_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,64}$")
MIN_PAIRING_TTL_SECONDS = 30
MAX_PAIRING_TTL_SECONDS = 3600
DEFAULT_PAIRING_TTL_SECONDS = 600
_UNSET: Any = object()


class PairingCodeError(ValueError):
    """Raised when a Desktop Node pairing code is invalid, expired, or already used."""


def _utc_now(clock: Callable[[], datetime] | None = None) -> datetime:
    dt = clock() if clock is not None else datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: str) -> datetime:
    text = str(raw or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _clean_label(raw: str | None, *, max_chars: int = 120, field_name: str = "value") -> str:
    if raw is None:
        return ""
    text = str(raw)
    if _has_control_chars(text):
        raise ValueError(f"{field_name} must not contain control characters")
    return " ".join(text.split()).strip()[:max_chars]


def validate_desktop_node_id(node_id: str) -> str:
    clean = str(node_id or "").strip()
    if not NODE_ID_RE.fullmatch(clean):
        raise ValueError(
            f"Invalid node_id '{node_id}': must match ^[a-zA-Z0-9_.-]{{1,64}}$"
        )
    return clean


def hash_desktop_secret(raw_secret: str) -> str:
    """Salted HMAC-SHA256 digest for pairing codes and per-node bearer credentials."""
    salt = secrets.token_hex(16)
    digest = hmac.new(
        salt.encode("ascii"),
        raw_secret.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"hmac-sha256${salt}${digest}"


def verify_desktop_secret(raw_secret: str, stored_hash: str) -> bool:
    if not raw_secret or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "hmac-sha256":
        return False
    salt, expected = parts[1], parts[2]
    if not salt or not expected:
        return False
    candidate = hmac.new(
        salt.encode("ascii"),
        raw_secret.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(candidate, expected)


@dataclass(frozen=True, slots=True)
class DesktopNodeRecord:
    """Sanitized metadata for a paired Owner Desktop Node (never carries token_hash)."""

    node_id: str
    owner_user_id: str
    name: str
    hostname: str
    platform: str
    status: str
    binary_available: bool
    driver_healthy: bool | None
    driver_error: str | None
    last_seen_at: str
    created_at: str
    revoked_at: str

    def to_dict(self, *, online: bool = False) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "owner_user_id": self.owner_user_id,
            "name": self.name,
            "hostname": self.hostname,
            "platform": self.platform,
            "status": self.status,
            "online": bool(online and self.status == "active"),
            "binary_available": self.binary_available,
            "driver_healthy": self.driver_healthy,
            "driver_error": self.driver_error,
            "last_seen_at": self.last_seen_at,
            "created_at": self.created_at,
            "revoked_at": self.revoked_at,
        }


def _row_to_record(row: Any) -> DesktopNodeRecord:
    raw_healthy = row["driver_healthy"]
    driver_healthy = None if raw_healthy is None else bool(int(raw_healthy))
    raw_err = row["driver_error"]
    driver_error = str(raw_err) if raw_err is not None and str(raw_err).strip() else None
    return DesktopNodeRecord(
        node_id=str(row["node_id"]),
        owner_user_id=str(row["owner_user_id"] or OWNER_USER_ID),
        name=str(row["name"] or row["node_id"]),
        hostname=str(row["hostname"] or ""),
        platform=str(row["platform"] or ""),
        status=str(row["status"] or "active"),
        binary_available=bool(int(row["binary_available"] or 0)),
        driver_healthy=driver_healthy,
        driver_error=driver_error,
        last_seen_at=str(row["last_seen_at"] or ""),
        created_at=str(row["created_at"] or ""),
        revoked_at=str(row["revoked_at"] or ""),
    )


class DesktopNodeStore:
    """SQLite store for Owner-only Desktop Node one-time pairing codes and hashed credentials."""

    def __init__(
        self,
        db_path: Path,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self._clock = clock
        self._db_initialized = False

    def _ensure_db(self) -> None:
        if not self._db_initialized:
            init_db(self.db_path)
            self._db_initialized = True

    def create_pairing_code_sync(
        self,
        created_by: str = OWNER_USER_ID,
        *,
        node_name: str = "",
        ttl_seconds: int = DEFAULT_PAIRING_TTL_SECONDS,
    ) -> tuple[str, str, str]:
        clean_actor = validate_user_id(created_by) if str(created_by or "").strip() else OWNER_USER_ID
        if clean_actor != OWNER_USER_ID:
            raise PermissionError("Only Owner may mint Desktop Node pairing codes.")
        clean_name = _clean_label(node_name, max_chars=120, field_name="node_name")
        ttl = int(ttl_seconds)
        if ttl < MIN_PAIRING_TTL_SECONDS or ttl > MAX_PAIRING_TTL_SECONDS:
            raise ValueError(
                f"ttl_seconds must be between {MIN_PAIRING_TTL_SECONDS} and {MAX_PAIRING_TTL_SECONDS}"
            )

        now = _utc_now(self._clock)
        created_at = _to_iso(now)
        expires_at = _to_iso(now + timedelta(seconds=ttl))
        prune_cutoff = _to_iso(now - timedelta(hours=24))
        raw_code = f"agdn_pair_{secrets.token_urlsafe(18)}"
        code_hash = hash_desktop_secret(raw_code)

        self._ensure_db()
        with connect_db(self.db_path) as conn:
            conn.execute(
                """
                DELETE FROM desktop_node_pairings
                WHERE (used_at != '' AND used_at < ?) OR expires_at < ?
                """,
                (prune_cutoff, prune_cutoff),
            )
            conn.execute(
                """
                INSERT INTO desktop_node_pairings (
                    code_hash, node_name, created_by, created_at, expires_at, used_at, node_id
                ) VALUES (?, ?, ?, ?, ?, '', '')
                """,
                (code_hash, clean_name, clean_actor, created_at, expires_at),
            )
            conn.commit()
        return raw_code, expires_at, clean_name

    async def create_pairing_code(
        self,
        created_by: str = OWNER_USER_ID,
        *,
        node_name: str = "",
        ttl_seconds: int = DEFAULT_PAIRING_TTL_SECONDS,
    ) -> tuple[str, str, str]:
        return await run_db(
            functools.partial(
                self.create_pairing_code_sync,
                created_by,
                node_name=node_name,
                ttl_seconds=ttl_seconds,
            )
        )

    def exchange_pairing_code_sync(
        self,
        code: str,
        *,
        name: str = "",
        hostname: str = "",
        platform: str = "",
    ) -> tuple[DesktopNodeRecord, str]:
        clean_code = str(code or "").strip()
        if not clean_code or _has_control_chars(clean_code):
            raise PairingCodeError("Invalid Desktop Node pairing code.")
        clean_name_arg = _clean_label(name, max_chars=120, field_name="name")
        clean_hostname = _clean_label(hostname, max_chars=120, field_name="hostname")
        clean_platform = _clean_label(platform, max_chars=64, field_name="platform")

        now = _utc_now(self._clock)
        now_iso = _to_iso(now)

        self._ensure_db()
        with connect_db(self.db_path) as conn:
            # Scan and HMAC-verify outside any write lock so pairing checks never stall other writers.
            rows = conn.execute(
                """
                SELECT code_hash, node_name, created_by, created_at, expires_at, used_at, node_id
                FROM desktop_node_pairings
                """
            ).fetchall()

            matched = None
            for row in rows:
                if verify_desktop_secret(clean_code, str(row["code_hash"] or "")):
                    matched = row

            if matched is None:
                raise PairingCodeError("Invalid Desktop Node pairing code.")
            if str(matched["used_at"] or "").strip():
                raise PairingCodeError("Desktop Node pairing code has already been used.")
            if _parse_iso(str(matched["expires_at"])) <= now:
                raise PairingCodeError("Desktop Node pairing code has expired.")

            node_id = f"dnode_{secrets.token_hex(6)}"
            raw_token = f"agdn_{secrets.token_urlsafe(32)}"
            token_hash = hash_desktop_secret(raw_token)
            resolved_name = (
                clean_name_arg
                or str(matched["node_name"] or "").strip()
                or clean_hostname
                or node_id
            )

            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """
                UPDATE desktop_node_pairings
                SET used_at = ?, node_id = ?
                WHERE code_hash = ? AND used_at = ''
                """,
                (now_iso, node_id, str(matched["code_hash"])),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise PairingCodeError("Desktop Node pairing code has already been used.")

            conn.execute(
                """
                INSERT INTO desktop_nodes (
                    node_id, owner_user_id, name, hostname, platform, token_hash,
                    status, binary_available, driver_healthy, driver_error,
                    last_seen_at, created_at, revoked_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', 0, NULL, NULL, ?, ?, '')
                """,
                (
                    node_id,
                    OWNER_USER_ID,
                    resolved_name,
                    clean_hostname,
                    clean_platform,
                    token_hash,
                    now_iso,
                    now_iso,
                ),
            )
            node_row = conn.execute(
                """
                SELECT node_id, owner_user_id, name, hostname, platform, status,
                       binary_available, driver_healthy, driver_error,
                       last_seen_at, created_at, revoked_at
                FROM desktop_nodes
                WHERE node_id = ?
                """,
                (node_id,),
            ).fetchone()
            conn.commit()
            return _row_to_record(node_row), raw_token

    async def exchange_pairing_code(
        self,
        code: str,
        *,
        name: str = "",
        hostname: str = "",
        platform: str = "",
    ) -> tuple[DesktopNodeRecord, str]:
        return await run_db(
            functools.partial(
                self.exchange_pairing_code_sync,
                code,
                name=name,
                hostname=hostname,
                platform=platform,
            )
        )

    def authenticate_node_token_sync(self, raw_token: str) -> DesktopNodeRecord | None:
        clean = str(raw_token or "").strip()
        if not clean or _has_control_chars(clean) or not self.db_path.is_file():
            return None
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT node_id, owner_user_id, name, hostname, platform, token_hash,
                       status, binary_available, driver_healthy, driver_error,
                       last_seen_at, created_at, revoked_at
                FROM desktop_nodes
                WHERE status = 'active'
                """
            ).fetchall()
        matched = None
        for row in rows:
            if verify_desktop_secret(clean, str(row["token_hash"] or "")):
                matched = row
        return _row_to_record(matched) if matched is not None else None

    async def authenticate_node_token(self, raw_token: str) -> DesktopNodeRecord | None:
        return await run_db(self.authenticate_node_token_sync, raw_token)

    def list_nodes_sync(self) -> list[DesktopNodeRecord]:
        if not self.db_path.is_file():
            return []
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT node_id, owner_user_id, name, hostname, platform, status,
                       binary_available, driver_healthy, driver_error,
                       last_seen_at, created_at, revoked_at
                FROM desktop_nodes
                ORDER BY created_at DESC, node_id ASC
                """
            ).fetchall()
        return [_row_to_record(r) for r in rows]

    async def list_nodes(self) -> list[DesktopNodeRecord]:
        return await run_db(self.list_nodes_sync)

    def get_node_sync(self, node_id: str) -> DesktopNodeRecord | None:
        clean_id = validate_desktop_node_id(node_id)
        if not self.db_path.is_file():
            return None
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT node_id, owner_user_id, name, hostname, platform, status,
                       binary_available, driver_healthy, driver_error,
                       last_seen_at, created_at, revoked_at
                FROM desktop_nodes
                WHERE node_id = ?
                """,
                (clean_id,),
            ).fetchone()
        return _row_to_record(row) if row is not None else None

    async def get_node(self, node_id: str) -> DesktopNodeRecord | None:
        return await run_db(self.get_node_sync, node_id)

    def update_node_health_sync(
        self,
        node_id: str,
        *,
        binary_available: Any = _UNSET,
        driver_healthy: Any = _UNSET,
        driver_error: Any = _UNSET,
        hostname: Any = _UNSET,
        platform: Any = _UNSET,
        name: Any = _UNSET,
        last_seen_at: Any = _UNSET,
    ) -> DesktopNodeRecord | None:
        clean_id = validate_desktop_node_id(node_id)
        if not self.db_path.is_file():
            return None
        self._ensure_db()
        updates: list[str] = []
        params: list[Any] = []

        if binary_available is not _UNSET and binary_available is not None:
            updates.append("binary_available = ?")
            params.append(1 if bool(binary_available) else 0)
        if driver_healthy is not _UNSET:
            updates.append("driver_healthy = ?")
            params.append(None if driver_healthy is None else (1 if bool(driver_healthy) else 0))
        if driver_error is not _UNSET:
            updates.append("driver_error = ?")
            if driver_error is None or not str(driver_error).strip():
                params.append(None)
            else:
                params.append(sanitize_desktop_text(str(driver_error).strip())[:500])
        if hostname is not _UNSET and hostname is not None:
            clean_host = _clean_label(str(hostname), max_chars=120, field_name="hostname")
            if clean_host:
                updates.append("hostname = ?")
                params.append(clean_host)
        if platform is not _UNSET and platform is not None:
            clean_plat = _clean_label(str(platform), max_chars=64, field_name="platform")
            if clean_plat:
                updates.append("platform = ?")
                params.append(clean_plat)
        if name is not _UNSET and name is not None:
            clean_name = _clean_label(str(name), max_chars=120, field_name="name")
            if clean_name:
                updates.append("name = ?")
                params.append(clean_name)
        if last_seen_at is not _UNSET and last_seen_at is not None:
            updates.append("last_seen_at = ?")
            params.append(str(last_seen_at).strip() or _to_iso(_utc_now(self._clock)))

        if not updates:
            return self.get_node_sync(clean_id)

        params.append(clean_id)
        with connect_db(self.db_path) as conn:
            conn.execute(
                f"UPDATE desktop_nodes SET {', '.join(updates)} WHERE node_id = ?",
                tuple(params),
            )
            conn.commit()
            row = conn.execute(
                """
                SELECT node_id, owner_user_id, name, hostname, platform, status,
                       binary_available, driver_healthy, driver_error,
                       last_seen_at, created_at, revoked_at
                FROM desktop_nodes
                WHERE node_id = ?
                """,
                (clean_id,),
            ).fetchone()
        return _row_to_record(row) if row is not None else None

    async def update_node_health(
        self,
        node_id: str,
        *,
        binary_available: Any = _UNSET,
        driver_healthy: Any = _UNSET,
        driver_error: Any = _UNSET,
        hostname: Any = _UNSET,
        platform: Any = _UNSET,
        name: Any = _UNSET,
        last_seen_at: Any = _UNSET,
    ) -> DesktopNodeRecord | None:
        return await run_db(
            functools.partial(
                self.update_node_health_sync,
                node_id,
                binary_available=binary_available,
                driver_healthy=driver_healthy,
                driver_error=driver_error,
                hostname=hostname,
                platform=platform,
                name=name,
                last_seen_at=last_seen_at,
            )
        )

    def revoke_node_sync(self, node_id: str) -> DesktopNodeRecord:
        clean_id = validate_desktop_node_id(node_id)
        now_iso = _to_iso(_utc_now(self._clock))
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT node_id, status, revoked_at
                FROM desktop_nodes
                WHERE node_id = ?
                """,
                (clean_id,),
            ).fetchone()
            if row is None:
                raise LookupError(f"Desktop Node '{clean_id}' not found")
            revoked_at = str(row["revoked_at"] or "").strip() or now_iso
            conn.execute(
                """
                UPDATE desktop_nodes
                SET status = 'revoked', revoked_at = ?
                WHERE node_id = ?
                """,
                (revoked_at, clean_id),
            )
            conn.commit()
            updated = conn.execute(
                """
                SELECT node_id, owner_user_id, name, hostname, platform, status,
                       binary_available, driver_healthy, driver_error,
                       last_seen_at, created_at, revoked_at
                FROM desktop_nodes
                WHERE node_id = ?
                """,
                (clean_id,),
            ).fetchone()
        return _row_to_record(updated)

    async def revoke_node(self, node_id: str) -> DesktopNodeRecord:
        return await run_db(self.revoke_node_sync, node_id)

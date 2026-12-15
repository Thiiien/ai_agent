from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.api.schemas import CompanionDeviceDTO, CompanionPlatform
from app.core.config import validate_user_id
from app.memory.db import connect_db, init_db, run_db

DEVICE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_.:-]{1,128}$")
VALID_PLATFORMS: frozenset[str] = frozenset({"android", "ios"})
VALID_COMPANION_CAPABILITIES: tuple[str, ...] = (
    "notifications.read",
    "calendar.read",
    "calendar.write",
    "contacts.search",
    "alarms.set",
    "apps.launch",
)
_VALID_CAP_SET: frozenset[str] = frozenset(VALID_COMPANION_CAPABILITIES)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def validate_companion_device_id(device_id: str) -> str:
    clean = device_id.strip()
    if not DEVICE_ID_PATTERN.fullmatch(clean):
        raise ValueError(
            f"Invalid device_id '{device_id}': must match ^[a-zA-Z0-9_.:-]{{1,128}}$"
        )
    return clean


def normalize_companion_capabilities(
    platform: str,
    raw_capabilities: Sequence[str | dict[str, Any]] | None,
) -> list[str]:
    clean_platform = platform.strip().lower()
    if clean_platform not in VALID_PLATFORMS:
        raise ValueError(f"Unsupported Companion Device platform '{platform}'")

    selected: list[str] = []
    seen: set[str] = set()
    for item in raw_capabilities or ():
        if isinstance(item, str):
            cap_id = item.strip()
        elif isinstance(item, dict):
            cap_id = str(item.get("id") or "").strip()
            if item.get("enabled") is False or item.get("supportedOnPlatform") is False:
                continue
            if item.get("permissionGranted") is False:
                continue
        else:
            raise ValueError(f"Unsupported capability entry: {item!r}")

        if not cap_id:
            continue
        if cap_id not in _VALID_CAP_SET:
            raise ValueError(f"Unsupported or deferred Companion Device capability '{cap_id}'")
        if clean_platform == "ios" and cap_id == "notifications.read":
            continue
        if cap_id not in seen:
            seen.add(cap_id)
            selected.append(cap_id)
    return selected


def _row_to_companion_dto(
    row: Any,
    *,
    online_device_ids: set[str] | None = None,
) -> CompanionDeviceDTO:
    caps_raw = json.loads(str(row["capabilities_json"] or "[]"))
    caps = [str(c) for c in caps_raw if str(c) in _VALID_CAP_SET] if isinstance(caps_raw, list) else []
    did = str(row["device_id"])
    revoked = bool(row["is_revoked"])
    is_online = bool(not revoked and online_device_ids and did in online_device_ids)
    return CompanionDeviceDTO(
        device_id=did,
        user_id=str(row["user_id"]),
        device_name=str(row["device_name"] or did),
        platform=str(row["platform"]),  # type: ignore[arg-type]
        capabilities=caps,
        online=is_online,
        revoked=revoked,
        last_seen_at=str(row["last_seen_at"] or ""),
        created_at=str(row["created_at"] or ""),
        updated_at=str(row["updated_at"] or ""),
    )


class CompanionDeviceStore:
    """SQLite-backed registry for per-User Companion Devices."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def _ensure_schema(self) -> None:
        init_db(self.db_path)

    async def register_or_update(
        self,
        *,
        user_id: str,
        device_id: str,
        device_name: str,
        platform: CompanionPlatform,
        capabilities: Sequence[str | dict[str, Any]] | None = None,
        online_device_ids: set[str] | None = None,
    ) -> CompanionDeviceDTO:
        clean_uid = validate_user_id(user_id.strip())
        clean_did = validate_companion_device_id(device_id)
        clean_platform = platform.strip().lower()
        if clean_platform not in VALID_PLATFORMS:
            raise ValueError(f"Unsupported Companion Device platform '{platform}'")
        clean_caps = normalize_companion_capabilities(clean_platform, capabilities)
        clean_name = device_name.strip()[:160] or clean_did
        now = _utc_now_iso()

        def _save() -> CompanionDeviceDTO:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                existing = conn.execute(
                    "SELECT * FROM companion_devices WHERE device_id = ?",
                    (clean_did,),
                ).fetchone()
                if existing is not None:
                    if str(existing["user_id"]) != clean_uid:
                        raise PermissionError(
                            f"Companion Device '{clean_did}' belongs to another User"
                        )
                    if bool(existing["is_revoked"]):
                        raise PermissionError(
                            f"Companion Device '{clean_did}' has been revoked by Owner"
                        )
                    conn.execute(
                        """
                        UPDATE companion_devices
                        SET device_name = ?, platform = ?, capabilities_json = ?,
                            last_seen_at = ?, updated_at = ?
                        WHERE device_id = ? AND user_id = ?
                        """,
                        (
                            clean_name,
                            clean_platform,
                            json.dumps(clean_caps, ensure_ascii=False),
                            now,
                            now,
                            clean_did,
                            clean_uid,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO companion_devices (
                            device_id, user_id, device_name, platform,
                            capabilities_json, is_revoked, last_seen_at,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
                        """,
                        (
                            clean_did,
                            clean_uid,
                            clean_name,
                            clean_platform,
                            json.dumps(clean_caps, ensure_ascii=False),
                            now,
                            now,
                            now,
                        ),
                    )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM companion_devices WHERE device_id = ?",
                    (clean_did,),
                ).fetchone()
                return _row_to_companion_dto(row, online_device_ids=online_device_ids)

        return await run_db(_save)

    async def get_device(
        self,
        device_id: str,
        *,
        online_device_ids: set[str] | None = None,
    ) -> CompanionDeviceDTO | None:
        clean_did = validate_companion_device_id(device_id)

        def _get() -> CompanionDeviceDTO | None:
            if not self.db_path.is_file():
                return None
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM companion_devices WHERE device_id = ?",
                    (clean_did,),
                ).fetchone()
                if row is None:
                    return None
                return _row_to_companion_dto(row, online_device_ids=online_device_ids)

        return await run_db(_get)

    async def list_for_user(
        self,
        user_id: str,
        *,
        online_device_ids: set[str] | None = None,
    ) -> list[CompanionDeviceDTO]:
        clean_uid = validate_user_id(user_id.strip())

        def _list() -> list[CompanionDeviceDTO]:
            if not self.db_path.is_file():
                return []
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    "SELECT * FROM companion_devices WHERE user_id = ? ORDER BY updated_at DESC",
                    (clean_uid,),
                ).fetchall()
            return [_row_to_companion_dto(r, online_device_ids=online_device_ids) for r in rows]

        return await run_db(_list)

    async def list_all_for_owner(
        self,
        *,
        online_device_ids: set[str] | None = None,
    ) -> list[CompanionDeviceDTO]:
        def _list() -> list[CompanionDeviceDTO]:
            if not self.db_path.is_file():
                return []
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    "SELECT * FROM companion_devices ORDER BY updated_at DESC"
                ).fetchall()
            return [_row_to_companion_dto(r, online_device_ids=online_device_ids) for r in rows]

        return await run_db(_list)

    async def sync_capabilities_for_user_device(
        self,
        *,
        user_id: str,
        device_id: str,
        capabilities: Sequence[str | dict[str, Any]] | None,
        online_device_ids: set[str] | None = None,
    ) -> CompanionDeviceDTO:
        clean_uid = validate_user_id(user_id.strip())
        clean_did = validate_companion_device_id(device_id)
        now = _utc_now_iso()

        def _sync() -> CompanionDeviceDTO:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM companion_devices WHERE device_id = ?",
                    (clean_did,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"Companion Device '{clean_did}' not found")
                if str(row["user_id"]) != clean_uid:
                    raise PermissionError(
                        f"Companion Device '{clean_did}' belongs to another User"
                    )
                if bool(row["is_revoked"]):
                    raise PermissionError(
                        f"Companion Device '{clean_did}' has been revoked by Owner"
                    )
                clean_caps = normalize_companion_capabilities(str(row["platform"]), capabilities)
                conn.execute(
                    """
                    UPDATE companion_devices
                    SET capabilities_json = ?, last_seen_at = ?, updated_at = ?
                    WHERE device_id = ?
                    """,
                    (json.dumps(clean_caps, ensure_ascii=False), now, now, clean_did),
                )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM companion_devices WHERE device_id = ?",
                    (clean_did,),
                ).fetchone()
                return _row_to_companion_dto(updated, online_device_ids=online_device_ids)

        return await run_db(_sync)

    async def touch_last_seen(self, device_id: str) -> None:
        clean_did = validate_companion_device_id(device_id)
        now = _utc_now_iso()

        def _touch() -> None:
            if not self.db_path.is_file():
                return
            with connect_db(self.db_path) as conn:
                conn.execute(
                    "UPDATE companion_devices SET last_seen_at = ? WHERE device_id = ?",
                    (now, clean_did),
                )
                conn.commit()

        await run_db(_touch)

    async def revoke_device(self, device_id: str) -> CompanionDeviceDTO:
        clean_did = validate_companion_device_id(device_id)
        now = _utc_now_iso()

        def _revoke() -> CompanionDeviceDTO:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM companion_devices WHERE device_id = ?",
                    (clean_did,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"Companion Device '{clean_did}' not found")
                conn.execute(
                    "UPDATE companion_devices SET is_revoked = 1, updated_at = ? WHERE device_id = ?",
                    (now, clean_did),
                )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM companion_devices WHERE device_id = ?",
                    (clean_did,),
                ).fetchone()
                return _row_to_companion_dto(updated, online_device_ids=set())

        return await run_db(_revoke)

from __future__ import annotations

import functools
import json
import os
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import Settings, resolve_runtime_dir, validate_user_id
from app.memory.db import connect_db, init_db, run_db

MAX_ALLOWED_APPS = 64
MAX_APP_NAME_CHARS = 128
MAX_BINARY_PATH_CHARS = 512
MAX_SESSION_NAME_CHARS = 64

_SESSION_NAME_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
_CMD_SHIM_SUFFIXES = frozenset({".cmd", ".bat"})
_ALLOWED_BINARY_SUFFIXES = frozenset({".exe", ".cmd", ".bat"})
_SHELL_METACHARS_RE = re.compile(r'[&|<>^%"!();`$\r\n\x00]')


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def normalize_allowed_apps(raw_apps: Sequence[str] | str) -> list[str]:
    """Trim, validate, bound, and case-insensitively deduplicate desktop allowed_apps."""
    if isinstance(raw_apps, str):
        items: Sequence[Any] = re.split(r"[,\n;]+", raw_apps)
    else:
        items = list(raw_apps)

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in items:
        if not isinstance(raw, str):
            raise ValueError("Each allowed_apps entry must be a string")
        if _has_control_chars(raw):
            raise ValueError("allowed_apps entries must not contain control characters or null bytes")
        item = " ".join(raw.split()).strip()
        if not item:
            continue
        if len(item) > MAX_APP_NAME_CHARS:
            raise ValueError(
                f"allowed_apps entry exceeds maximum length of {MAX_APP_NAME_CHARS} characters"
            )
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(item)
            if len(cleaned) > MAX_ALLOWED_APPS:
                raise ValueError(f"allowed_apps cannot contain more than {MAX_ALLOWED_APPS} entries")
    return cleaned


def _check_cmd_shim_safe(path: str, args: Sequence[str] = ()) -> str | None:
    if Path(path).suffix.lower() not in _CMD_SHIM_SUFFIXES:
        return None
    if _has_control_chars(path) or _SHELL_METACHARS_RE.search(path):
        return "Resolved .cmd/.bat binary path contains unsafe shell characters."
    for arg in args:
        arg_str = str(arg)
        if _has_control_chars(arg_str) or _SHELL_METACHARS_RE.search(arg_str):
            return "Arguments for .cmd/.bat shim contain unsafe shell characters."
    return None


def validate_binary_path(raw: str | None) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("binary_path must be a string")
    if _has_control_chars(raw):
        raise ValueError("binary_path must not contain control characters or null bytes")
    clean = raw.strip()
    if not clean:
        return ""
    if len(clean) > MAX_BINARY_PATH_CHARS:
        raise ValueError(f"binary_path exceeds maximum length of {MAX_BINARY_PATH_CHARS} characters")
    if _SHELL_METACHARS_RE.search(clean):
        raise ValueError("binary_path contains disallowed shell metacharacters")
    parsed = Path(clean)
    suffix_lower = parsed.suffix.casefold()
    stem = (
        parsed.name[: -len(parsed.suffix)].casefold()
        if suffix_lower in _ALLOWED_BINARY_SUFFIXES
        else parsed.name.casefold()
    )
    if stem != "agent-desktop":
        raise ValueError(
            "binary_path must point to the 'agent-desktop' executable "
            "(basename must be 'agent-desktop', optionally with .exe, .cmd, or .bat)."
        )
    return clean


def validate_session_name(raw: str | None) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("session_name must be a string")
    if _has_control_chars(raw):
        raise ValueError("session_name must not contain control characters or null bytes")
    clean = raw.strip()
    if not clean:
        return ""
    if len(clean) > MAX_SESSION_NAME_CHARS or not _SESSION_NAME_RE.fullmatch(clean):
        raise ValueError(
            "Invalid session_name: must match ^[a-zA-Z0-9._-]{1,64}$"
        )
    return clean


def _bundled_binary_candidates(runtime_dir: str | Path | None = None) -> list[Path]:
    names = ("agent-desktop.exe", "agent-desktop") if os.name == "nt" else ("agent-desktop",)
    dirs: list[Path] = [resolve_runtime_dir("data/bin", configured_root=runtime_dir)]
    cwd_bin = (Path.cwd() / "data" / "bin").resolve()
    if cwd_bin not in dirs:
        dirs.append(cwd_bin)
    return [directory / name for directory in dirs for name in names]


def discover_binary(
    override_path: str | None = None,
    *,
    default_binary: str = "agent-desktop",
    runtime_dir: str | Path | None = None,
) -> tuple[str | None, bool, str | None]:
    """Resolve the local agent-desktop executable across Windows (.cmd/.exe) and POSIX.

    Prefers the bundled `<runtime_dir>/data/bin/agent-desktop(.exe)` executable before
    falling back to system `PATH` when no explicit path is configured.

    Returns (resolved_path, available, error_message).
    """
    raw = override_path if (override_path is not None and str(override_path).strip()) else default_binary
    if not isinstance(raw, str) or _has_control_chars(raw):
        return None, False, "Configured agent-desktop binary path contains invalid control characters."
    configured = raw.strip() or "agent-desktop"
    if len(configured) > MAX_BINARY_PATH_CHARS:
        return None, False, f"Configured binary path exceeds {MAX_BINARY_PATH_CHARS} characters."

    candidate = Path(configured).expanduser()
    is_explicit_path = (
        any(sep in configured for sep in ("/", "\\"))
        or configured.startswith((".", "~"))
        or bool(candidate.drive)
    )

    if is_explicit_path:
        if candidate.is_file():
            resolved = str(candidate.resolve())
            if os.name != "nt" and not os.access(resolved, os.X_OK):
                return resolved, False, f"Configured agent-desktop binary '{configured}' is not executable."
            if os.name == "nt":
                shim_err = _check_cmd_shim_safe(resolved)
                if shim_err:
                    return None, False, shim_err
            return resolved, True, None
        if os.name == "nt" and not candidate.suffix:
            found_win = shutil.which(str(candidate))
            if found_win:
                resolved = str(Path(found_win).resolve())
                shim_err = _check_cmd_shim_safe(resolved)
                if shim_err:
                    return None, False, shim_err
                return resolved, True, None
        return None, False, f"Configured agent-desktop binary not found at '{configured}'."

    if configured.casefold() in {"agent-desktop", "agent-desktop.exe"}:
        for bundled in _bundled_binary_candidates(runtime_dir=runtime_dir):
            if bundled.is_file():
                resolved = str(bundled.resolve())
                if os.name != "nt" and not os.access(resolved, os.X_OK):
                    return resolved, False, f"Bundled agent-desktop binary '{resolved}' is not executable."
                if os.name == "nt":
                    shim_err = _check_cmd_shim_safe(resolved)
                    if shim_err:
                        return None, False, shim_err
                return resolved, True, None

    found = shutil.which(configured)
    if found:
        resolved = str(Path(found).resolve())
        if os.name == "nt":
            shim_err = _check_cmd_shim_safe(resolved)
            if shim_err:
                return None, False, shim_err
        return resolved, True, None

    return (
        None,
        False,
        f"Could not find '{configured}' in data/bin or on PATH. Install agent-desktop or configure an explicit binary_path.",
    )


@dataclass(frozen=True, slots=True)
class DesktopConfig:
    enabled: bool = False
    allowed_apps: tuple[str, ...] = ()
    binary_path: str = ""
    session_name: str = ""
    updated_by: str = ""
    updated_at: str = ""
    last_kill_switch_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "allowed_apps": list(self.allowed_apps),
            "binary_path": self.binary_path,
            "session_name": self.session_name,
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
            "last_kill_switch_at": self.last_kill_switch_at,
        }


class DesktopConfigStore:
    """SQLite-backed singleton configuration store for Owner-controlled desktop automation."""

    def __init__(self, db_path: Path, settings: Settings | None = None) -> None:
        self.db_path = Path(db_path)
        self.settings = settings
        self._db_initialized = False

    def _ensure_db(self) -> None:
        if not self._db_initialized:
            init_db(self.db_path)
            self._db_initialized = True

    def effective_binary(self, config: DesktopConfig) -> str:
        if config.binary_path:
            return config.binary_path
        if self.settings is not None and self.settings.agent_desktop_binary.strip():
            return self.settings.agent_desktop_binary.strip()
        return "agent-desktop"

    def effective_session(self, config: DesktopConfig) -> str:
        if config.session_name:
            return config.session_name
        if self.settings is not None and self.settings.agent_desktop_session.strip():
            return self.settings.agent_desktop_session.strip()
        return ""

    def _row_to_config(self, row: Any) -> DesktopConfig:
        if row is None:
            return DesktopConfig()
        try:
            raw_apps = json.loads(str(row["allowed_apps_json"] or "[]"))
        except json.JSONDecodeError:
            raw_apps = []
        apps = tuple(normalize_allowed_apps(raw_apps)) if isinstance(raw_apps, list) else ()
        return DesktopConfig(
            enabled=bool(int(row["enabled"] or 0)),
            allowed_apps=apps,
            binary_path=str(row["binary_path"] or ""),
            session_name=str(row["session_name"] or ""),
            updated_by=str(row["updated_by"] or ""),
            updated_at=str(row["updated_at"] or ""),
            last_kill_switch_at=str(row["last_kill_switch_at"] or ""),
        )

    def get_config_sync(self) -> DesktopConfig:
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT enabled, allowed_apps_json, binary_path, session_name,
                       updated_by, updated_at, last_kill_switch_at
                FROM desktop_automation_config
                WHERE id = 1
                """
            ).fetchone()
        return self._row_to_config(row)

    async def get_config(self) -> DesktopConfig:
        return await run_db(self.get_config_sync)

    def update_config_sync(
        self,
        *,
        enabled: bool | None = None,
        allowed_apps: Sequence[str] | None = None,
        binary_path: str | None = None,
        session_name: str | None = None,
        updated_by: str = "owner",
    ) -> DesktopConfig:
        clean_actor = validate_user_id(updated_by) if str(updated_by or "").strip() else "owner"
        validated_apps = (
            tuple(normalize_allowed_apps(allowed_apps)) if allowed_apps is not None else None
        )
        validated_binary = validate_binary_path(binary_path) if binary_path is not None else None
        validated_session = (
            validate_session_name(session_name) if session_name is not None else None
        )
        now = _utc_now_iso()

        self._ensure_db()
        with connect_db(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT enabled, allowed_apps_json, binary_path, session_name,
                       updated_by, updated_at, last_kill_switch_at
                FROM desktop_automation_config
                WHERE id = 1
                """
            ).fetchone()
            current = self._row_to_config(row)
            next_enabled = current.enabled if enabled is None else bool(enabled)
            next_apps = current.allowed_apps if validated_apps is None else validated_apps
            next_binary = current.binary_path if validated_binary is None else validated_binary
            next_session = current.session_name if validated_session is None else validated_session
            conn.execute(
                """
                INSERT INTO desktop_automation_config (
                    id, enabled, allowed_apps_json, binary_path, session_name,
                    updated_by, updated_at, last_kill_switch_at
                )
                VALUES (1, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    enabled = excluded.enabled,
                    allowed_apps_json = excluded.allowed_apps_json,
                    binary_path = excluded.binary_path,
                    session_name = excluded.session_name,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at,
                    last_kill_switch_at = excluded.last_kill_switch_at
                """,
                (
                    1 if next_enabled else 0,
                    json.dumps(list(next_apps), ensure_ascii=False),
                    next_binary,
                    next_session,
                    clean_actor,
                    now,
                    current.last_kill_switch_at,
                ),
            )
            conn.commit()
        return DesktopConfig(
            enabled=next_enabled,
            allowed_apps=next_apps,
            binary_path=next_binary,
            session_name=next_session,
            updated_by=clean_actor,
            updated_at=now,
            last_kill_switch_at=current.last_kill_switch_at,
        )

    async def update_config(
        self,
        *,
        enabled: bool | None = None,
        allowed_apps: Sequence[str] | None = None,
        binary_path: str | None = None,
        session_name: str | None = None,
        updated_by: str = "owner",
    ) -> DesktopConfig:
        return await run_db(
            functools.partial(
                self.update_config_sync,
                enabled=enabled,
                allowed_apps=allowed_apps,
                binary_path=binary_path,
                session_name=session_name,
                updated_by=updated_by,
            )
        )

    def record_kill_switch_sync(self, *, updated_by: str = "owner") -> DesktopConfig:
        clean_actor = validate_user_id(updated_by) if str(updated_by or "").strip() else "owner"
        now = _utc_now_iso()
        self._ensure_db()
        with connect_db(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO desktop_automation_config (
                    id, enabled, allowed_apps_json, binary_path, session_name,
                    updated_by, updated_at, last_kill_switch_at
                )
                VALUES (1, 0, '[]', '', '', ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    enabled = 0,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at,
                    last_kill_switch_at = excluded.last_kill_switch_at
                """,
                (clean_actor, now, now),
            )
            row = conn.execute(
                """
                SELECT enabled, allowed_apps_json, binary_path, session_name,
                       updated_by, updated_at, last_kill_switch_at
                FROM desktop_automation_config
                WHERE id = 1
                """
            ).fetchone()
            conn.commit()
        return self._row_to_config(row)

    async def record_kill_switch(self, *, updated_by: str = "owner") -> DesktopConfig:
        return await run_db(
            functools.partial(self.record_kill_switch_sync, updated_by=updated_by)
        )

from __future__ import annotations

from pathlib import Path

from app.core.config import validate_user_id

BLOCKED_NAMES = frozenset({".env", ".git", ".ssh", "keys", "ai_agent.db"})
BLOCKED_SUFFIXES = frozenset({".pem", ".key", ".pfx", ".p12", ".db", ".sqlite", ".sqlite3"})


def is_sensitive_path(path: Path, base: Path | None = None) -> bool:
    parts = path.parts
    if base is not None:
        try:
            parts = path.relative_to(base).parts
        except ValueError:
            parts = path.parts

    for part in parts:
        lower = part.lower()
        if lower in BLOCKED_NAMES or lower.startswith(".env."):
            return True
        if Path(lower).suffix in BLOCKED_SUFFIXES:
            return True
    return False


def resolve_user_sandbox_path(
    sandbox_base: Path,
    user_id: str,
    relative_path: str,
) -> Path:
    clean_uid = validate_user_id(user_id)
    candidate = Path(relative_path)
    if candidate.is_absolute() or candidate.drive:
        raise PermissionError(f"Access denied: absolute path '{relative_path}' is not allowed.")

    user_root = (sandbox_base / clean_uid).resolve()
    user_root.mkdir(parents=True, exist_ok=True)
    target = (user_root / candidate).resolve()

    if target != user_root and user_root not in target.parents:
        raise PermissionError(
            f"Access denied: '{relative_path}' escapes user sandbox '{clean_uid}'."
        )
    if target != user_root and is_sensitive_path(target, user_root):
        raise PermissionError(
            f"Access denied: '{relative_path}' references a protected resource."
        )
    return target


def resolve_allowed_ingest_path(
    raw_path: str | Path,
    allowed_roots: list[Path],
) -> Path:
    target = Path(raw_path).resolve()
    resolved_roots = [root.resolve() for root in allowed_roots]

    matched_root: Path | None = None
    for root in resolved_roots:
        if target == root or root in target.parents:
            matched_root = root
            break

    if matched_root is None:
        raise PermissionError(
            f"Access denied: '{raw_path}' is outside ALLOWED_INGEST_DIRS."
        )
    if is_sensitive_path(target, matched_root) or is_sensitive_path(Path(target.name)):
        raise PermissionError(
            f"Access denied: '{raw_path}' references a protected resource."
        )
    return target

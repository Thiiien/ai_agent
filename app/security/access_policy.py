from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.core.config import validate_user_id

OWNER_USER_ID = "owner"
Visibility = Literal["private", "restricted", "public"]
VALID_VISIBILITIES: frozenset[str] = frozenset({"private", "restricted", "public"})


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated caller identity resolved at the API trust boundary."""

    user_id: str
    is_owner: bool
    impersonated_by: str | None = None

    @classmethod
    def from_user_id(
        cls,
        user_id: str,
        *,
        impersonated_by: str | None = None,
    ) -> Principal:
        clean_id = validate_user_id(user_id)
        clean_imp = validate_user_id(impersonated_by) if impersonated_by else None
        return cls(
            user_id=clean_id,
            is_owner=(clean_id == OWNER_USER_ID),
            impersonated_by=clean_imp,
        )


def normalize_access_policy(
    owner_id: str,
    visibility: str = "private",
    allowed_users: Sequence[str] | None = None,
) -> tuple[str, Visibility, list[str]]:
    clean_owner = validate_user_id(owner_id)
    clean_vis = visibility.strip().lower()
    if clean_vis not in VALID_VISIBILITIES:
        raise ValueError(f"Invalid visibility '{visibility}': expected private, restricted, or public")

    if clean_vis in ("private", "public"):
        return clean_owner, clean_vis, []  # type: ignore[return-value]

    deduped: list[str] = []
    seen: set[str] = {clean_owner}
    for raw_uid in allowed_users or []:
        uid = validate_user_id(str(raw_uid).strip())
        if uid not in seen:
            seen.add(uid)
            deduped.append(uid)
    return clean_owner, "restricted", deduped


def can_read_document(
    user: Principal,
    owner_id: str,
    visibility: str,
    allowed_users: Sequence[str],
) -> bool:
    """Deterministic pre-LLM access check for a Knowledge Document."""
    if user.user_id == owner_id:
        return True
    if visibility == "public":
        return True
    if visibility == "restricted" and user.user_id in allowed_users:
        return True
    return False


def list_authorized_doc_ids(conn: sqlite3.Connection, user: Principal) -> set[str]:
    """Return every doc_id in knowledge_documents that the calling User may read."""
    rows = conn.execute(
        "SELECT doc_id, owner_id, visibility, allowed_users_json FROM knowledge_documents"
    ).fetchall()
    allowed: set[str] = set()
    for row in rows:
        raw_list = json.loads(row["allowed_users_json"] or "[]")
        users = raw_list if isinstance(raw_list, list) else []
        if can_read_document(user, str(row["owner_id"]), str(row["visibility"]), users):
            allowed.add(str(row["doc_id"]))
    return allowed

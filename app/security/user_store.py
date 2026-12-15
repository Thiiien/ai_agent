from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import shutil
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import validate_user_id
from app.memory.db import connect_db, init_db, run_db
from app.security.access_policy import OWNER_USER_ID, Principal
from app.tools.sandbox import is_sensitive_path

MIN_TOKEN_LENGTH = 12


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_access_token() -> str:
    return f"ag_{secrets.token_urlsafe(24)}"


def normalize_or_generate_token(raw_token: str | None) -> str:
    if raw_token is None or not raw_token.strip():
        return generate_access_token()
    clean = raw_token.strip()
    if len(clean) < MIN_TOKEN_LENGTH:
        raise ValueError(f"Access token must be at least {MIN_TOKEN_LENGTH} characters long.")
    return clean


def _count_sandbox_files(sandbox_dir: Path, user_id: str) -> int:
    user_root = (sandbox_dir / user_id).resolve()
    if not user_root.is_dir():
        return 0
    count = 0
    for item in user_root.rglob("*"):
        if item.is_file() and not is_sensitive_path(item, user_root):
            count += 1
    return count


class UserStore:
    """SQLite-backed User & SHA-256 hashed Bearer Token store compatible with static API_TOKENS."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def _ensure_schema(self) -> None:
        init_db(self.db_path)

    async def has_any_configured_tokens(self, env_tokens: Mapping[str, str]) -> bool:
        if env_tokens:
            return True
        if not self.db_path.is_file():
            return False

        def _query() -> bool:
            try:
                with connect_db(self.db_path) as conn:
                    row = conn.execute(
                        "SELECT 1 FROM users WHERE token_hash != '' AND is_active = 1 LIMIT 1"
                    ).fetchone()
                    return row is not None
            except sqlite3.OperationalError:
                return False

        return await run_db(_query)

    def has_owner_credential_sync(self, env_tokens: Mapping[str, str]) -> bool:
        if OWNER_USER_ID in env_tokens.values():
            return True
        if not self.db_path.is_file():
            return False
        try:
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT 1 FROM users WHERE user_id = ? AND token_hash != '' AND is_active = 1",
                    (OWNER_USER_ID,),
                ).fetchone()
                return row is not None
        except sqlite3.OperationalError:
            return False

    async def has_owner_credential(self, env_tokens: Mapping[str, str]) -> bool:
        if OWNER_USER_ID in env_tokens.values():
            return True
        if not self.db_path.is_file():
            return False
        return await run_db(self.has_owner_credential_sync, env_tokens)

    async def bootstrap_owner_token(
        self,
        raw_token: str | None = None,
        *,
        env_tokens: Mapping[str, str] | None = None,
    ) -> str:
        if await self.has_owner_credential(env_tokens or {}):
            raise PermissionError("Owner credential is already configured.")
        return await self.reset_owner_token(raw_token)

    async def reset_owner_token(self, raw_token: str | None = None) -> str:
        token = normalize_or_generate_token(raw_token)
        digest = hash_token(token)
        now = _utc_now_iso()

        def _upsert() -> None:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO users (
                        user_id, display_name, is_owner, token_hash, is_active, created_at, updated_at
                    ) VALUES (?, 'Owner', 1, ?, 1, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        is_owner = 1,
                        token_hash = excluded.token_hash,
                        is_active = 1,
                        updated_at = excluded.updated_at
                    """,
                    (OWNER_USER_ID, digest, now, now),
                )
                conn.commit()

        await run_db(_upsert)
        return token

    async def authenticate_token(
        self,
        provided_token: str,
        env_tokens: Mapping[str, str],
    ) -> Principal | None:
        clean = provided_token.strip()
        if not clean:
            return None
        provided_hash = hash_token(clean)

        def _lookup() -> tuple[Principal | None, set[str]]:
            disabled_ids: set[str] = set()
            if self.db_path.is_file():
                try:
                    with connect_db(self.db_path) as conn:
                        rows = conn.execute(
                            "SELECT user_id, is_owner, token_hash, is_active FROM users"
                        ).fetchall()
                    for row in rows:
                        uid = str(row["user_id"])
                        if not bool(row["is_active"]):
                            disabled_ids.add(uid)
                            continue
                        stored_hash = str(row["token_hash"] or "")
                        if stored_hash and hmac.compare_digest(stored_hash, provided_hash):
                            is_own = bool(row["is_owner"]) or uid == OWNER_USER_ID
                            return Principal(user_id=uid, is_owner=is_own), disabled_ids
                except sqlite3.OperationalError:
                    pass
            return None, disabled_ids

        db_principal, disabled_users = await run_db(_lookup)
        if db_principal is not None:
            return db_principal

        for expected_token, mapped_uid in env_tokens.items():
            if hmac.compare_digest(clean, expected_token):
                if mapped_uid in disabled_users:
                    return None
                return Principal.from_user_id(mapped_uid)
        return None

    async def create_user(
        self,
        user_id: str,
        *,
        display_name: str = "",
        raw_token: str | None = None,
        sandbox_dir: Path | None = None,
    ) -> tuple[dict[str, Any], str]:
        clean_uid = validate_user_id(user_id.strip())
        if clean_uid == OWNER_USER_ID:
            raise ValueError("Use Owner bootstrap or rotate-token for 'owner'.")
        token = normalize_or_generate_token(raw_token)
        digest = hash_token(token)
        now = _utc_now_iso()
        clean_name = display_name.strip()[:120] or clean_uid

        def _insert() -> dict[str, Any]:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                existing = conn.execute(
                    "SELECT 1 FROM users WHERE user_id = ?",
                    (clean_uid,),
                ).fetchone()
                if existing is not None:
                    raise ValueError(f"User '{clean_uid}' already exists.")
                conn.execute(
                    """
                    INSERT INTO users (
                        user_id, display_name, is_owner, token_hash, is_active, created_at, updated_at
                    ) VALUES (?, ?, 0, ?, 1, ?, ?)
                    """,
                    (clean_uid, clean_name, digest, now, now),
                )
                conn.commit()
            if sandbox_dir is not None:
                (sandbox_dir / clean_uid).mkdir(parents=True, exist_ok=True)
            return {
                "user_id": clean_uid,
                "display_name": clean_name,
                "is_owner": False,
                "is_active": True,
                "created_at": now,
                "updated_at": now,
            }

        created = await run_db(_insert)
        return created, token

    async def update_user(
        self,
        user_id: str,
        *,
        display_name: str | None = None,
        is_active: bool | None = None,
    ) -> dict[str, Any] | None:
        clean_uid = validate_user_id(user_id.strip())
        if clean_uid == OWNER_USER_ID and is_active is False:
            raise ValueError("Cannot disable the Owner account.")
        now = _utc_now_iso()

        def _update() -> dict[str, Any] | None:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM users WHERE user_id = ?",
                    (clean_uid,),
                ).fetchone()
                if row is None:
                    if display_name is None and is_active is None:
                        return None
                    new_name = (display_name or clean_uid).strip()[:120] or clean_uid
                    new_active = 1 if (True if is_active is None else is_active) else 0
                    is_own = 1 if clean_uid == OWNER_USER_ID else 0
                    conn.execute(
                        """
                        INSERT INTO users (
                            user_id, display_name, is_owner, token_hash, is_active, created_at, updated_at
                        ) VALUES (?, ?, ?, '', ?, ?, ?)
                        """,
                        (clean_uid, new_name, is_own, new_active, now, now),
                    )
                else:
                    new_name = (
                        display_name.strip()[:120]
                        if display_name is not None
                        else str(row["display_name"])
                    )
                    new_active = (
                        (1 if is_active else 0)
                        if is_active is not None
                        else int(row["is_active"])
                    )
                    conn.execute(
                        "UPDATE users SET display_name = ?, is_active = ?, updated_at = ? WHERE user_id = ?",
                        (new_name, new_active, now, clean_uid),
                    )
                conn.commit()
                updated = conn.execute(
                    "SELECT user_id, display_name, is_owner, is_active, created_at, updated_at "
                    "FROM users WHERE user_id = ?",
                    (clean_uid,),
                ).fetchone()
                if updated is None:
                    return None
                return {
                    "user_id": str(updated["user_id"]),
                    "display_name": str(updated["display_name"]),
                    "is_owner": bool(updated["is_owner"]),
                    "is_active": bool(updated["is_active"]),
                    "created_at": str(updated["created_at"]),
                    "updated_at": str(updated["updated_at"]),
                }

        return await run_db(_update)

    async def rotate_user_token(
        self,
        user_id: str,
        *,
        raw_token: str | None = None,
    ) -> str:
        clean_uid = validate_user_id(user_id.strip())
        if clean_uid == OWNER_USER_ID:
            return await self.reset_owner_token(raw_token)
        token = normalize_or_generate_token(raw_token)
        digest = hash_token(token)
        now = _utc_now_iso()

        def _rotate() -> None:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT 1 FROM users WHERE user_id = ?",
                    (clean_uid,),
                ).fetchone()
                if row is None:
                    conn.execute(
                        """
                        INSERT INTO users (
                            user_id, display_name, is_owner, token_hash, is_active, created_at, updated_at
                        ) VALUES (?, ?, 0, ?, 1, ?, ?)
                        """,
                        (clean_uid, clean_uid, digest, now, now),
                    )
                else:
                    conn.execute(
                        "UPDATE users SET token_hash = ?, is_active = 1, updated_at = ? WHERE user_id = ?",
                        (digest, now, clean_uid),
                    )
                conn.commit()

        await run_db(_rotate)
        return token

    async def list_users_with_stats(
        self,
        *,
        sandbox_dir: Path,
        env_tokens: Mapping[str, str],
    ) -> list[dict[str, Any]]:
        env_user_ids = set(env_tokens.values())

        def _collect() -> list[dict[str, Any]]:
            self._ensure_schema()
            with connect_db(self.db_path) as conn:
                db_users = {
                    str(r["user_id"]): dict(r)
                    for r in conn.execute("SELECT * FROM users").fetchall()
                }
                sess_counts = {
                    str(r["user_id"]): int(r["cnt"])
                    for r in conn.execute(
                        "SELECT user_id, COUNT(*) AS cnt FROM sessions GROUP BY user_id"
                    ).fetchall()
                }
                mem_counts = {
                    str(r["user_id"]): int(r["cnt"])
                    for r in conn.execute(
                        "SELECT user_id, COUNT(*) AS cnt FROM memories GROUP BY user_id"
                    ).fetchall()
                }
                task_counts = {
                    str(r["user_id"]): int(r["cnt"])
                    for r in conn.execute(
                        "SELECT user_id, COUNT(*) AS cnt FROM tasks GROUP BY user_id"
                    ).fetchall()
                }
                doc_counts = {
                    str(r["owner_id"]): int(r["cnt"])
                    for r in conn.execute(
                        "SELECT owner_id, COUNT(*) AS cnt FROM knowledge_documents GROUP BY owner_id"
                    ).fetchall()
                }

            all_uids: set[str] = {OWNER_USER_ID}
            all_uids.update(env_user_ids)
            all_uids.update(db_users.keys())
            all_uids.update(sess_counts.keys())
            all_uids.update(mem_counts.keys())
            all_uids.update(task_counts.keys())
            all_uids.update(doc_counts.keys())
            if sandbox_dir.is_dir():
                for child in sandbox_dir.iterdir():
                    if child.is_dir():
                        try:
                            all_uids.add(validate_user_id(child.name))
                        except ValueError:
                            continue

            ordered = sorted(all_uids, key=lambda u: (0 if u == OWNER_USER_ID else 1, u))
            items: list[dict[str, Any]] = []
            for uid in ordered:
                row = db_users.get(uid)
                in_db = bool(row and row.get("token_hash"))
                in_env = uid in env_user_ids
                if in_db and in_env:
                    source = "sqlite+env"
                elif in_db:
                    source = "sqlite"
                elif in_env:
                    source = "env"
                else:
                    source = "unconfigured"

                is_active = bool(row["is_active"]) if row is not None else True
                is_owner = (uid == OWNER_USER_ID) or bool(row and row["is_owner"])
                display = (
                    str(row["display_name"])
                    if row and str(row["display_name"]).strip()
                    else ("Owner" if is_owner else uid)
                )
                items.append(
                    {
                        "user_id": uid,
                        "display_name": display,
                        "is_owner": is_owner,
                        "is_active": is_active,
                        "has_token": in_db or in_env,
                        "auth_source": source,
                        "session_count": sess_counts.get(uid, 0),
                        "memory_count": mem_counts.get(uid, 0),
                        "task_count": task_counts.get(uid, 0),
                        "document_count": doc_counts.get(uid, 0),
                        "sandbox_file_count": _count_sandbox_files(sandbox_dir, uid),
                        "created_at": str(row["created_at"]) if row else "",
                        "updated_at": str(row["updated_at"]) if row else "",
                    }
                )
            return items

        return await run_db(_collect)

    async def delete_user_cascade(
        self,
        user_id: str,
        *,
        ingestor: Any | None,
        sandbox_dir: Path,
    ) -> dict[str, int]:
        clean_uid = validate_user_id(user_id.strip())
        if clean_uid == OWNER_USER_ID:
            raise ValueError("Cannot delete the Owner account.")

        def _purge() -> dict[str, int]:
            self._ensure_schema()
            stats = {
                "users": 0,
                "sessions": 0,
                "memories": 0,
                "tasks": 0,
                "approvals": 0,
                "documents": 0,
                "sandbox_files": 0,
            }
            with connect_db(self.db_path) as conn:
                owned_docs = [
                    str(r["doc_id"])
                    for r in conn.execute(
                        "SELECT doc_id FROM knowledge_documents WHERE owner_id = ?",
                        (clean_uid,),
                    ).fetchall()
                ]
                if ingestor is not None and owned_docs:
                    collection = ingestor.get_collection()
                    for doc_id in owned_docs:
                        collection.delete(where={"doc_id": doc_id})

                for doc_id in owned_docs:
                    conn.execute("DELETE FROM knowledge_chunks WHERE doc_id = ?", (doc_id,))
                stats["documents"] = conn.execute(
                    "DELETE FROM knowledge_documents WHERE owner_id = ?",
                    (clean_uid,),
                ).rowcount

                restricted_rows = conn.execute(
                    "SELECT doc_id, allowed_users_json FROM knowledge_documents WHERE visibility = 'restricted'"
                ).fetchall()
                for r in restricted_rows:
                    allowed = json.loads(r["allowed_users_json"] or "[]")
                    if isinstance(allowed, list) and clean_uid in allowed:
                        filtered = [u for u in allowed if u != clean_uid]
                        conn.execute(
                            "UPDATE knowledge_documents SET allowed_users_json = ? WHERE doc_id = ?",
                            (json.dumps(filtered, ensure_ascii=False), str(r["doc_id"])),
                        )

                stats["approvals"] = conn.execute(
                    "DELETE FROM pending_approvals WHERE user_id = ?",
                    (clean_uid,),
                ).rowcount
                stats["tasks"] = conn.execute(
                    "DELETE FROM tasks WHERE user_id = ?",
                    (clean_uid,),
                ).rowcount
                stats["memories"] = conn.execute(
                    "DELETE FROM memories WHERE user_id = ?",
                    (clean_uid,),
                ).rowcount
                conn.execute("DELETE FROM user_profiles WHERE user_id = ?", (clean_uid,))
                conn.execute("DELETE FROM bridge_access_policies WHERE user_id = ?", (clean_uid,))
                stats["companion_devices"] = conn.execute(
                    "DELETE FROM companion_devices WHERE user_id = ?",
                    (clean_uid,),
                ).rowcount
                stats["sessions"] = conn.execute(
                    "DELETE FROM sessions WHERE user_id = ?",
                    (clean_uid,),
                ).rowcount
                stats["users"] = conn.execute(
                    "DELETE FROM users WHERE user_id = ?",
                    (clean_uid,),
                ).rowcount
                conn.commit()

            sandbox_root = sandbox_dir.resolve()
            target_dir = (sandbox_root / clean_uid).resolve()
            if target_dir != sandbox_root and sandbox_root in target_dir.parents and target_dir.is_dir():
                stats["sandbox_files"] = sum(1 for p in target_dir.rglob("*") if p.is_file())
                shutil.rmtree(target_dir, ignore_errors=True)

            return stats

        return await run_db(_purge)

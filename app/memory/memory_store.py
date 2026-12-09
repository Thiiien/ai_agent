from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any

from agent_framework import tool
from pydantic import Field

from app.core.config import validate_user_id
from app.memory.db import connect_db, run_db
from app.security.access_policy import Principal
from app.tools.notes_files import truncate_tool_output

MAX_PROFILE_CHARS = 800
MAX_FACT_CHARS = 400
_WORD_TOKEN_RE = re.compile(r"\w+", flags=re.UNICODE)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_safe_fts_query(raw_query: str) -> str:
    """Turn arbitrary user input into a safe FTS5 MATCH expression immune to syntax errors."""
    tokens = [tok for tok in _WORD_TOKEN_RE.findall(raw_query) if tok]
    if not tokens:
        return ""
    return " OR ".join(f'"{tok}"*' for tok in tokens[:12])


class MemoryStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    async def get_profile(self, user_id: str) -> str:
        clean_uid = validate_user_id(user_id)

        def _read() -> str:
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT profile_text FROM user_profiles WHERE user_id = ?",
                    (clean_uid,),
                ).fetchone()
                return str(row["profile_text"]) if row else ""

        return await run_db(_read)

    async def upsert_profile(self, user_id: str, profile_text: str) -> str:
        clean_uid = validate_user_id(user_id)
        trimmed = profile_text.strip()[:MAX_PROFILE_CHARS]
        now = _utc_now_iso()

        def _write() -> None:
            with connect_db(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO user_profiles (user_id, profile_text, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        profile_text = excluded.profile_text,
                        updated_at = excluded.updated_at
                    """,
                    (clean_uid, trimmed, now),
                )
                conn.commit()

        await run_db(_write)
        return trimmed

    async def remember_fact(
        self,
        user_id: str,
        category: str,
        fact: str,
    ) -> tuple[int, bool]:
        """Store an episodic fact per user; returns (memory_id, created_new)."""
        clean_uid = validate_user_id(user_id)
        clean_cat = (" ".join(category.split()) or "general")[:64]
        clean_fact = " ".join(fact.split())[:MAX_FACT_CHARS]
        if not clean_fact:
            raise ValueError("Nội dung ký ức ('fact') không được để trống.")
        now = _utc_now_iso()

        def _insert_or_dedup() -> tuple[int, bool]:
            with connect_db(self.db_path) as conn:
                existing = conn.execute(
                    "SELECT id FROM memories WHERE user_id = ? AND LOWER(fact) = LOWER(?)",
                    (clean_uid, clean_fact),
                ).fetchone()
                if existing is not None:
                    return int(existing["id"]), False
                cur = conn.execute(
                    "INSERT INTO memories (user_id, category, fact, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (clean_uid, clean_cat, clean_fact, now),
                )
                conn.commit()
                return int(cur.lastrowid or 0), True

        return await run_db(_insert_or_dedup)

    async def recall_facts(
        self,
        user_id: str,
        query: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        clean_uid = validate_user_id(user_id)
        safe_limit = max(1, min(limit, 50))
        fts_expr = build_safe_fts_query(query)
        if not fts_expr:
            return await self.list_facts(clean_uid, limit=safe_limit)

        def _search() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT m.id, m.category, m.fact, m.created_at
                    FROM memories_fts AS f
                    JOIN memories AS m ON m.id = f.rowid
                    WHERE m.user_id = ? AND memories_fts MATCH ?
                    ORDER BY bm25(memories_fts), m.id DESC
                    LIMIT ?
                    """,
                    (clean_uid, fts_expr, safe_limit),
                ).fetchall()
                return [dict(r) for r in rows]

        return await run_db(_search)

    async def list_facts(
        self,
        user_id: str,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clean_uid = validate_user_id(user_id)
        safe_limit = max(1, min(limit, 200))

        def _list() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    "SELECT id, category, fact, created_at FROM memories "
                    "WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                    (clean_uid, safe_limit),
                ).fetchall()
                return [dict(r) for r in rows]

        return await run_db(_list)

    async def forget_fact(self, user_id: str, memory_id: int) -> bool:
        clean_uid = validate_user_id(user_id)

        def _delete() -> bool:
            with connect_db(self.db_path) as conn:
                cur = conn.execute(
                    "DELETE FROM memories WHERE id = ? AND user_id = ?",
                    (memory_id, clean_uid),
                )
                conn.commit()
                return cur.rowcount > 0

        return await run_db(_delete)


def build_memory_tools(user: Principal, store: MemoryStore) -> list[Any]:
    bound_uid = user.user_id

    @tool(
        description=(
            "Ghi nhớ một thông tin, sở thích, thói quen hoặc quy tắc làm việc đáng nhớ "
            "về người dùng hiện tại để dùng xuyên suốt các phiên sau."
        )
    )
    async def remember_user_fact(
        fact: Annotated[
            str,
            Field(description="Sự thật hoặc sở thích ngắn gọn cần ghi nhớ về người dùng"),
        ],
        category: Annotated[
            str,
            Field(description="Nhóm phân loại (ví dụ: 'preference', 'work', 'tech_stack')"),
        ] = "general",
    ) -> str:
        mem_id, created = await store.remember_fact(bound_uid, category, fact)
        if not created:
            return f"Ký ức này đã tồn tại (#{mem_id}), không lưu trùng lặp."
        return f"Đã ghi nhớ ký ức #{mem_id} [{category}]: {fact.strip()[:MAX_FACT_CHARS]}"

    @tool(
        description=(
            "Tìm lại các ký ức, sở thích và thông tin cá nhân đã lưu về người dùng hiện tại "
            "theo từ khóa liên quan."
        )
    )
    async def recall_user_facts(
        query: Annotated[
            str,
            Field(description="Từ khóa tìm kiếm ký ức liên quan về người dùng"),
        ],
    ) -> str:
        items = await store.recall_facts(bound_uid, query, limit=6)
        if not items:
            return "Chưa có ký ức liên quan nào được lưu."
        lines = [f"#{item['id']} [{item['category']}] {item['fact']}" for item in items]
        return truncate_tool_output("\n".join(lines))

    @tool(description="Xóa một ký ức lỗi thời hoặc không còn đúng theo mã ID.")
    async def forget_user_fact(
        memory_id: Annotated[
            int,
            Field(description="Mã số ID của ký ức cần xóa"),
        ],
    ) -> str:
        if memory_id <= 0:
            raise ValueError("Tham số 'memory_id' phải là số nguyên dương.")
        deleted = await store.forget_fact(bound_uid, memory_id)
        if not deleted:
            return f"Không tìm thấy ký ức #{memory_id}."
        return f"Đã xóa ký ức #{memory_id}."

    return [remember_user_fact, recall_user_facts, forget_user_fact]

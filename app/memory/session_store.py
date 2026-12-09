from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from agent_framework import AgentSession

from app.memory.db import connect_db, run_db

_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9_.:-]{1,128}$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_session_id(session_id: str) -> str:
    clean = session_id.strip()
    if not _SESSION_ID_RE.fullmatch(clean):
        raise ValueError(f"Invalid session_id '{session_id}'")
    return clean


def serialize_session(session: AgentSession) -> str:
    return json.dumps(session.to_dict(), ensure_ascii=False)


def deserialize_session(raw_json: str) -> AgentSession:
    return AgentSession.from_dict(json.loads(raw_json))


def extract_readable_messages(state_dict: dict[str, Any]) -> list[dict[str, str]]:
    state = state_dict.get("state", {})
    raw_messages = (
        state.get("in_memory", {}).get("messages")
        if isinstance(state.get("in_memory"), dict)
        else None
    )
    if raw_messages is None:
        raw_messages = state.get("messages", [])

    readable: list[dict[str, str]] = []
    for msg in raw_messages or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role", ""))
        parts = [
            str(item.get("text", ""))
            for item in msg.get("contents", [])
            if isinstance(item, dict) and item.get("type") == "text" and item.get("text")
        ]
        text = "".join(parts)
        if role and text:
            readable.append({"role": role, "text": text})
    return readable


@dataclass(slots=True)
class LoadedSession:
    session_id: str
    session: AgentSession
    title: str
    summary: str
    turn_count: int


class SessionStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    async def load_or_create(
        self,
        session_id: str | None,
        user_id: str,
        agent: Any,
    ) -> LoadedSession:
        resolved_id = (
            validate_session_id(session_id)
            if session_id and session_id.strip()
            else f"sess_{uuid4().hex[:12]}"
        )

        def _load() -> sqlite3.Row | None:  # type: ignore[name-defined]
            with connect_db(self.db_path) as conn:
                return conn.execute(
                    "SELECT user_id, title, state_json, summary, turn_count "
                    "FROM sessions WHERE session_id = ?",
                    (resolved_id,),
                ).fetchone()

        row = await run_db(_load)
        if row is None:
            return LoadedSession(
                session_id=resolved_id,
                session=agent.create_session(session_id=resolved_id),
                title="",
                summary="",
                turn_count=0,
            )

        if row["user_id"] != user_id:
            raise PermissionError(f"Access denied to session '{resolved_id}'")

        return LoadedSession(
            session_id=resolved_id,
            session=deserialize_session(row["state_json"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            turn_count=int(row["turn_count"]),
        )

    async def save(
        self,
        *,
        session_id: str,
        user_id: str,
        session: AgentSession,
        title: str,
        summary: str = "",
        turn_count: int = 1,
    ) -> None:
        clean_id = validate_session_id(session_id)
        raw_state = serialize_session(session)
        now = _utc_now_iso()

        def _upsert() -> None:
            with connect_db(self.db_path) as conn:
                cur = conn.execute(
                    """
                    INSERT INTO sessions (
                        session_id, user_id, title, state_json, summary, turn_count, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        title = excluded.title,
                        state_json = excluded.state_json,
                        summary = excluded.summary,
                        turn_count = excluded.turn_count,
                        updated_at = excluded.updated_at
                    WHERE sessions.user_id = excluded.user_id
                    """,
                    (clean_id, user_id, title, raw_state, summary, turn_count, now, now),
                )
                if cur.rowcount == 0:
                    raise PermissionError(f"Access denied to session '{clean_id}'")
                conn.commit()

        await run_db(_upsert)

    async def list_for_user(self, user_id: str) -> list[dict[str, Any]]:
        def _query() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    "SELECT session_id, title, summary, turn_count, created_at, updated_at "
                    "FROM sessions WHERE user_id = ? ORDER BY updated_at DESC",
                    (user_id,),
                ).fetchall()
                return [dict(r) for r in rows]

        return await run_db(_query)

    async def get_for_user(self, session_id: str, user_id: str) -> dict[str, Any] | None:
        clean_id = validate_session_id(session_id)

        def _query() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT session_id, title, state_json, summary, turn_count, created_at, updated_at "
                    "FROM sessions WHERE session_id = ? AND user_id = ?",
                    (clean_id, user_id),
                ).fetchone()
                if row is None:
                    return None
                state_dict = json.loads(row["state_json"])
                return {
                    "session_id": str(row["session_id"]),
                    "title": str(row["title"]),
                    "summary": str(row["summary"]),
                    "turn_count": int(row["turn_count"]),
                    "created_at": str(row["created_at"]),
                    "updated_at": str(row["updated_at"]),
                    "messages": extract_readable_messages(state_dict),
                }

        return await run_db(_query)

    async def delete_for_user(self, session_id: str, user_id: str) -> bool:
        clean_id = validate_session_id(session_id)

        def _delete() -> bool:
            with connect_db(self.db_path) as conn:
                cur = conn.execute(
                    "DELETE FROM sessions WHERE session_id = ? AND user_id = ?",
                    (clean_id, user_id),
                )
                conn.commit()
                return cur.rowcount > 0

        return await run_db(_delete)

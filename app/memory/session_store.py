from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from agent_framework import AgentSession, ChatContext, ChatMiddleware, Message

from app.core.reasoning import strip_reasoning_and_markup, strip_reasoning_thoughts
from app.memory.db import connect_db, run_db
from app.security.secret_guard import redact_inline_secrets

_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9_.:-]{1,128}$")
MAX_HISTORY_APPROX_TOKENS = 2200
TARGET_POST_COMPACT_TOKENS = 1200
MAX_HISTORY_MESSAGES = 16
RETAIN_TAIL_MESSAGES = 6
MAX_SUMMARY_CHARS = 1000


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_session_id(session_id: str) -> str:
    clean = session_id.strip()
    if not _SESSION_ID_RE.fullmatch(clean):
        raise ValueError(f"Invalid session_id '{session_id}'")
    return clean


def _sanitize_assistant_messages_in_state(state_dict: dict[str, Any]) -> dict[str, Any]:
    state = state_dict.get("state")
    if not isinstance(state, dict):
        return state_dict
    containers: list[list[Any]] = []
    in_mem = state.get("in_memory")
    if isinstance(in_mem, dict) and isinstance(in_mem.get("messages"), list):
        containers.append(in_mem["messages"])
    if isinstance(state.get("messages"), list):
        containers.append(state["messages"])
    for raw_messages in containers:
        for msg in raw_messages:
            if not isinstance(msg, dict) or str(msg.get("role", "")) != "assistant":
                continue
            for item in msg.get("contents") or []:
                if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
                    item["text"] = strip_reasoning_and_markup(str(item["text"]))
    return state_dict


def serialize_session(session: AgentSession) -> str:
    clean_dict = _sanitize_assistant_messages_in_state(session.to_dict())
    return redact_inline_secrets(json.dumps(clean_dict, ensure_ascii=False))


def deserialize_session(raw_json: str) -> AgentSession:
    return AgentSession.from_dict(json.loads(raw_json))


def extract_readable_messages(
    state_dict: dict[str, Any],
    *,
    skip_stale_assistant: bool = False,
) -> list[dict[str, str]]:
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
        if skip_stale_assistant and role != "user":
            props = msg.get("additional_properties")
            if isinstance(props, dict) and props.get("kb_stale"):
                continue
        parts = [
            str(item.get("text", ""))
            for item in msg.get("contents", [])
            if isinstance(item, dict) and item.get("type") == "text" and item.get("text")
        ]
        text = "".join(parts)
        if role == "assistant":
            text = strip_reasoning_and_markup(text)
        if role and text:
            readable.append({"role": role, "text": text})
    return readable


def _message_char_len(msg: Message) -> int:
    total = len(msg.text or "")
    for item in msg.contents or []:
        for attr in ("arguments", "result"):
            val = getattr(item, attr, None)
            if val:
                total += len(str(val))
    return total


def estimate_messages_tokens(messages: Sequence[Message]) -> int:
    return sum(_message_char_len(m) for m in messages) // 3


def find_safe_user_cut_index(
    convo: Sequence[Message],
    retain_tail: int = RETAIN_TAIL_MESSAGES,
    max_tail_tokens: int = TARGET_POST_COMPACT_TOKENS,
) -> int:
    """Pick a cut index so the retained tail starts on 'user' and fits the token budget."""
    user_indices = [i for i, m in enumerate(convo) if m.role == "user"]
    if len(user_indices) <= 1:
        return 0

    target_start = max(1, len(convo) - retain_tail)
    candidates = [i for i in user_indices if i > 0]
    chosen = candidates[0]
    for idx in candidates:
        if idx <= target_start:
            chosen = idx
        else:
            break

    # Advance forward across user turn boundaries until tail fits max_tail_tokens
    for idx in candidates:
        if idx < chosen:
            continue
        chosen = idx
        if estimate_messages_tokens(convo[chosen:]) <= max_tail_tokens:
            break
    return chosen


def _format_messages_for_summary(messages: Sequence[Message]) -> str:
    lines: list[str] = []
    for msg in messages:
        if msg.additional_properties.get("kb_stale") and msg.role != "user":
            continue
        raw_txt = msg.text or ""
        if msg.role == "assistant":
            raw_txt = strip_reasoning_thoughts(raw_txt)
        text = raw_txt.strip()
        if text:
            lines.append(f"{msg.role}: {text[:400]}")
    return "\n".join(lines)


async def summarize_history_slice(
    chat_client: Any,
    existing_summary: str,
    older_messages: Sequence[Message],
) -> str:
    clean_existing = strip_reasoning_thoughts(existing_summary or "")
    transcript = _format_messages_for_summary(older_messages)
    if not transcript:
        return clean_existing[:MAX_SUMMARY_CHARS]

    prompt_parts = []
    if clean_existing.strip():
        prompt_parts.append(f"Tóm tắt cũ:\n{clean_existing.strip()}")
    prompt_parts.append(f"Các lượt hội thoại cần gộp thêm:\n{transcript}")
    prompt = "\n\n".join(prompt_parts)

    try:
        summarizer = chat_client.as_agent(
            name="ContextSummarizer",
            instructions=(
                "Tóm tắt ngắn gọn bối cảnh hội thoại dưới dạng gạch đầu dòng súc tích "
                "(mục tiêu của người dùng, quyết định đã chốt, dữ kiện/tệp quan trọng). "
                "Tối đa 8 dòng, giữ nguyên ngôn ngữ của hội thoại."
            ),
        )
        resp = await summarizer.run(prompt)
        summary_text = strip_reasoning_thoughts(resp.text or "").strip()
        if summary_text:
            return summary_text[:MAX_SUMMARY_CHARS]
    except Exception:  # noqa: BLE001
        pass

    fallback = (
        f"{clean_existing.strip()}\n{transcript}".strip()
        if clean_existing.strip()
        else transcript
    )
    return fallback[-MAX_SUMMARY_CHARS:]


def compact_agent_session_history(
    session: AgentSession,
    max_tail_tokens: int = TARGET_POST_COMPACT_TOKENS,
) -> None:
    """Trim already-summarized older turns from AgentSession state on a safe user boundary."""
    in_mem = session.state.get("in_memory")
    if not isinstance(in_mem, dict):
        return
    messages = in_mem.get("messages")
    if not isinstance(messages, list) or len(messages) <= 2:
        return
    cut_idx = find_safe_user_cut_index(
        messages,
        retain_tail=RETAIN_TAIL_MESSAGES + 2,
        max_tail_tokens=max_tail_tokens,
    )
    if cut_idx > 0:
        in_mem["messages"] = messages[cut_idx:]


def append_turn_to_session(
    session: AgentSession,
    user_message: str,
    assistant_reply: str,
) -> None:
    """Record a completed workflow turn into AgentSession history for cross-mode continuity."""
    in_mem = session.state.setdefault("in_memory", {})
    if not isinstance(in_mem, dict):
        return
    messages = in_mem.setdefault("messages", [])
    if isinstance(messages, list):
        clean_reply = strip_reasoning_and_markup(assistant_reply or "")
        messages.append(Message(role="user", contents=[user_message]))
        messages.append(
            Message(role="assistant", contents=[clean_reply], author_name="PersonalAssistant")
        )


class RollingContextMiddleware(ChatMiddleware):
    """MAF chat middleware keeping conversation history within the configured token budget."""

    def __init__(
        self,
        chat_client: Any,
        initial_summary: str = "",
        *,
        max_history_tokens: int = MAX_HISTORY_APPROX_TOKENS,
        target_post_compact_tokens: int = TARGET_POST_COMPACT_TOKENS,
        max_history_messages: int = MAX_HISTORY_MESSAGES,
        allow_llm_summary: bool = True,
    ) -> None:
        self.chat_client = chat_client
        self.summary = initial_summary
        self.compacted = False
        self.max_history_tokens = max_history_tokens
        self.target_post_compact_tokens = target_post_compact_tokens
        self.max_history_messages = max_history_messages
        self.allow_llm_summary = allow_llm_summary

    async def process(
        self,
        context: ChatContext,
        call_next: Callable[[], Awaitable[None]],
    ) -> None:
        system_msgs = [
            m
            for m in context.messages
            if m.role == "system"
            and not (m.text or "").startswith("[Tóm tắt hội thoại trước đó]")
        ]
        convo = [m for m in context.messages if m.role != "system"]

        if (
            not self.compacted
            and (
                estimate_messages_tokens(convo) > self.max_history_tokens
                or len(convo) > self.max_history_messages
            )
        ):
            cut_idx = find_safe_user_cut_index(
                convo,
                max_tail_tokens=self.target_post_compact_tokens,
            )
            if cut_idx > 0:
                if self.allow_llm_summary:
                    self.summary = await summarize_history_slice(
                        self.chat_client,
                        self.summary,
                        convo[:cut_idx],
                    )
                    self.compacted = True
                convo = list(convo[cut_idx:])

        if self.summary.strip():
            summary_msg = Message(
                role="system",
                contents=[f"[Tóm tắt hội thoại trước đó]\n{self.summary.strip()}"],
            )
            context.messages = [*system_msgs, summary_msg, *convo]
        else:
            context.messages = [*system_msgs, *convo]

        await call_next()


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
        clean_summary = strip_reasoning_thoughts(summary or "")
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
                    (clean_id, user_id, title, raw_state, clean_summary, turn_count, now, now),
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

    async def get_agent_session_if_exists(
        self,
        session_id: str,
        user_id: str,
    ) -> AgentSession | None:
        clean_id = validate_session_id(session_id)

        def _load() -> AgentSession | None:
            if not self.db_path.is_file():
                return None
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT state_json FROM sessions WHERE session_id = ? AND user_id = ?",
                    (clean_id, user_id),
                ).fetchone()
                if row is None:
                    return None
                return deserialize_session(str(row["state_json"]))

        return await run_db(_load)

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

    async def list_all_for_owner(
        self,
        *,
        user_id: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(limit, 500))
        clean_uid = user_id.strip()

        def _query() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                if clean_uid:
                    rows = conn.execute(
                        "SELECT session_id, user_id, title, summary, turn_count, created_at, updated_at "
                        "FROM sessions WHERE user_id = ? ORDER BY updated_at DESC LIMIT ?",
                        (clean_uid, capped),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT session_id, user_id, title, summary, turn_count, created_at, updated_at "
                        "FROM sessions ORDER BY updated_at DESC LIMIT ?",
                        (capped,),
                    ).fetchall()
                return [dict(r) for r in rows]

        return await run_db(_query)

    async def get_any_for_owner(self, session_id: str) -> dict[str, Any] | None:
        clean_id = validate_session_id(session_id)

        def _query() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT session_id, user_id, title, state_json, summary, turn_count, created_at, updated_at "
                    "FROM sessions WHERE session_id = ?",
                    (clean_id,),
                ).fetchone()
                if row is None:
                    return None
                state_dict = json.loads(row["state_json"])
                return {
                    "session_id": str(row["session_id"]),
                    "user_id": str(row["user_id"]),
                    "title": str(row["title"]),
                    "summary": str(row["summary"]),
                    "turn_count": int(row["turn_count"]),
                    "created_at": str(row["created_at"]),
                    "updated_at": str(row["updated_at"]),
                    "messages": extract_readable_messages(state_dict),
                }

        return await run_db(_query)

    async def delete_any_for_owner(self, session_id: str) -> bool:
        clean_id = validate_session_id(session_id)

        def _delete() -> bool:
            with connect_db(self.db_path) as conn:
                cur = conn.execute(
                    "DELETE FROM sessions WHERE session_id = ?",
                    (clean_id,),
                )
                conn.commit()
                return cur.rowcount > 0

        return await run_db(_delete)

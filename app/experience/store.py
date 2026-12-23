from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import threading
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from app.memory.db import connect_db, run_db
from app.memory.memory_store import build_safe_fts_query
from app.security.secret_guard import (
    _DB_URI_RE,
    _ODBC_CONN_RE,
    contains_secret_or_connection_string,
    redact_inline_secrets,
)

ExperienceSource = Literal["auto_tool_error", "owner_chat", "owner_manual"]
ExperienceStatus = Literal["pending", "active", "rejected"]

VALID_SOURCES: frozenset[str] = frozenset({"auto_tool_error", "owner_chat", "owner_manual"})
VALID_STATUSES: frozenset[str] = frozenset({"pending", "active", "rejected"})

MAX_DOMAIN_CHARS = 48
MAX_CUE_CHARS = 240
MAX_LESSON_CHARS = 480
MAX_EVIDENCE_CHARS = 800
MAX_TOOL_NAME_CHARS = 80
DEFAULT_MAX_INJECTED_LESSONS = 5
DEFAULT_MAX_INJECTED_CHARS = 1500

_EXPERIENCE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS experience_lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id TEXT NOT NULL UNIQUE,
    domain TEXT NOT NULL DEFAULT 'general',
    cue TEXT NOT NULL,
    cue_norm TEXT NOT NULL,
    lesson TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'owner_manual',
    status TEXT NOT NULL DEFAULT 'pending',
    hit_count INTEGER NOT NULL DEFAULT 1,
    tool_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    approved_by TEXT NOT NULL DEFAULT '',
    approved_at TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_experience_lessons_domain_cue
    ON experience_lessons(domain, cue_norm);
CREATE INDEX IF NOT EXISTS idx_experience_lessons_status_updated
    ON experience_lessons(status, updated_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS experience_lessons_fts USING fts5(
    domain,
    cue,
    lesson,
    evidence,
    tool_name,
    content='experience_lessons',
    content_rowid='id',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS experience_lessons_ai AFTER INSERT ON experience_lessons BEGIN
    INSERT INTO experience_lessons_fts(rowid, domain, cue, lesson, evidence, tool_name)
    VALUES (new.id, new.domain, new.cue, new.lesson, new.evidence, new.tool_name);
END;

CREATE TRIGGER IF NOT EXISTS experience_lessons_ad AFTER DELETE ON experience_lessons BEGIN
    INSERT INTO experience_lessons_fts(experience_lessons_fts, rowid, domain, cue, lesson, evidence, tool_name)
    VALUES ('delete', old.id, old.domain, old.cue, old.lesson, old.evidence, old.tool_name);
END;

CREATE TRIGGER IF NOT EXISTS experience_lessons_au AFTER UPDATE ON experience_lessons BEGIN
    INSERT INTO experience_lessons_fts(experience_lessons_fts, rowid, domain, cue, lesson, evidence, tool_name)
    VALUES ('delete', old.id, old.domain, old.cue, old.lesson, old.evidence, old.tool_name);
    INSERT INTO experience_lessons_fts(rowid, domain, cue, lesson, evidence, tool_name)
    VALUES (new.id, new.domain, new.cue, new.lesson, new.evidence, new.tool_name);
END;
"""

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")
_SCRIPT_STYLE_RE = re.compile(
    r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>",
    re.IGNORECASE | re.DOTALL,
)
_PROMPT_TAG_RE = re.compile(
    r"<\s*/?\s*(?:system|assistant|developer|tool_call|instructions?|user_document"
    r"|untrusted_web_source|untrusted_desktop_observation|untrusted_notification"
    r"|untrusted_gmail_summary)\b[^>]*>",
    re.IGNORECASE,
)
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+|the\s+)?"
        r"(?:previous|prior|above|system)\s+(?:instructions?|rules?|prompts?)\b[^.!?\n]*[.!?]?",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:new|override|updated)\s+(?:system\s+)?instructions?\s*[:\-][^\n]*",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:system|assistant|developer)\s*:\s*[^\n]*", re.IGNORECASE),
    re.compile(
        r"\b(?:call|invoke|execute|run)\s+(?:the\s+)?(?:tool|function)\b[^\n]*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bbỏ qua\s+(?:mọi|tất cả)?\s*(?:hướng dẫn|chỉ dẫn|lệnh)\s*(?:trước đó|phía trên)?\b[^.!?\n]*[.!?]?",
        re.IGNORECASE,
    ),
)
_BEARER_TOKEN_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+)?\b")
_HEADER_SECRET_RE = re.compile(
    r"(?i)\b(authorization|x-api-key|api-key|x-auth-token)\s*:\s*[^\s,;\"']{8,}"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(?:\+\d{1,3}[\s.-]?(?:\(?\d{2,4}\)?[\s.-]?){2,4}\d{2,4}"
    r"|0\d{2,3}[\s.-]?\d{3}[\s.-]?\d{3,4}"
    r"|\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4})"
    r"(?![A-Za-z0-9_])"
)
_WHITESPACE_RE = re.compile(r"\s+")
_DOMAIN_CLEAN_RE = re.compile(r"[^a-z0-9_-]+")
_TRANSIENT_ERROR_RE = re.compile(
    r"(?i)\b(?:"
    r"timeout|timed\s*out|time\s*out"
    r"|connection\s+(?:refused|reset|aborted|closed|timed\s*out|error|failed)"
    r"|network\s+(?:unreachable|error|down|timeout)"
    r"|temporary\s+failure\s+in\s+name\s+resolution"
    r"|name\s+or\s+service\s+not\s+known|getaddrinfo\s+failed|dns\s+lookup\s+failed"
    r"|econnrefused|econnreset|etimedout|ehostunreach|enetunreach|broken\s+pipe"
    r"|service\s+unavailable|bad\s+gateway|gateway\s+timeout"
    r"|rate\s+limit(?:ed)?|too\s+many\s+requests"
    r"|temporarily\s+unavailable|http\s*(?:429|502|503|504)\b"
    r")"
)

_TOOL_DOMAIN_MAP: dict[str, str] = {
    "list_sandbox_files": "sandbox",
    "read_sandbox_file": "sandbox",
    "write_personal_note": "sandbox",
    "delete_sandbox_file": "sandbox",
    "search_personal_knowledge": "knowledge",
    "learn_knowledge_note": "knowledge",
    "remember_user_fact": "memory",
    "recall_user_facts": "memory",
    "forget_user_fact": "memory",
    "manage_todo_task": "tasks",
    "get_current_datetime": "tasks",
    "web_search": "web",
    "fetch_webpage": "web",
    "list_connected_devices": "bridges",
    "control_connected_device": "bridges",
    "read_device_notifications": "companion",
    "read_device_calendar": "companion",
    "create_device_calendar_event": "companion",
    "search_device_contacts": "companion",
    "set_device_alarm_or_timer": "companion",
    "launch_device_app_or_map": "companion",
    "schedule_routine": "scheduler",
    "list_scheduled_routines": "scheduler",
    "pause_scheduled_routine": "scheduler",
    "resume_scheduled_routine": "scheduler",
    "cancel_scheduled_routine": "scheduler",
    "run_morning_digest_now": "scheduler",
    "list_google_calendar_events": "connectors",
    "create_google_calendar_event": "connectors",
    "list_google_tasks": "connectors",
    "create_google_task": "connectors",
    "list_unread_gmail_summaries": "connectors",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_domain(raw: str) -> str:
    cleaned = _DOMAIN_CLEAN_RE.sub("_", str(raw or "").strip().lower()).strip("_-")
    return cleaned[:MAX_DOMAIN_CHARS] or "general"


def normalize_cue_key(cue: str) -> str:
    return _WHITESPACE_RE.sub(" ", str(cue or "").strip().casefold())


def infer_experience_domain(tool_name: str) -> str:
    clean = str(tool_name or "").strip()
    if not clean:
        return "general"
    if clean in _TOOL_DOMAIN_MAP:
        return _TOOL_DOMAIN_MAP[clean]
    if clean.startswith("desktop_"):
        return "desktop"
    if clean.startswith("mcp_"):
        return "mcp"
    return "general"


def infer_active_domains_from_tools(tools: Sequence[Any]) -> list[str]:
    domains: list[str] = []
    seen: set[str] = set()
    for tool_obj in tools:
        name = tool_obj if isinstance(tool_obj, str) else str(getattr(tool_obj, "name", "") or "")
        dom = infer_experience_domain(name)
        if dom not in seen:
            seen.add(dom)
            domains.append(dom)
    return domains


def is_transient_tool_error(error_text: str, exc: BaseException | None = None) -> bool:
    """Return True for transient network/timeout/availability errors that should not become lessons."""
    if exc is not None:
        if isinstance(exc, (FileNotFoundError, PermissionError)):
            return False
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
            return True
        exc_name = type(exc).__name__.lower()
        if any(tok in exc_name for tok in ("timeout", "connecterror", "networkerror", "remoteprotocol")):
            return True
    return bool(_TRANSIENT_ERROR_RE.search(str(error_text or "")))


def _replace_phone_match(match: re.Match[str]) -> str:
    raw = match.group(0)
    if _ISO_DATE_RE.fullmatch(raw):
        return raw
    digits = sum(ch.isdigit() for ch in raw)
    if 9 <= digits <= 15:
        return "[REDACTED_PHONE]"
    return raw


def scrub_experience_text(raw: str, *, max_chars: int = MAX_EVIDENCE_CHARS) -> str:
    """Strip prompt injections, secrets, connection strings, Bearer tokens, and PII."""
    text = str(raw or "")
    if not text:
        return ""
    text = _CONTROL_CHARS_RE.sub(" ", text)
    text = _SCRIPT_STYLE_RE.sub(" ", text)
    text = _PROMPT_TAG_RE.sub(" ", text)
    for pattern in _INJECTION_PATTERNS:
        text = pattern.sub(" ", text)
    text = redact_inline_secrets(text)
    text = _DB_URI_RE.sub("[REDACTED_DB_URI]", text)
    text = _ODBC_CONN_RE.sub("[REDACTED_CONN_STR]", text)
    text = _BEARER_TOKEN_RE.sub(r"\1[REDACTED_TOKEN]", text)
    text = _JWT_RE.sub("[REDACTED_TOKEN]", text)
    text = _HEADER_SECRET_RE.sub(r"\1: [REDACTED_SECRET]", text)
    text = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    text = _PHONE_RE.sub(_replace_phone_match, text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if contains_secret_or_connection_string(text):
        text = _DB_URI_RE.sub("[REDACTED_DB_URI]", redact_inline_secrets(text))
        text = _ODBC_CONN_RE.sub("[REDACTED_CONN_STR]", text)
    if max_chars > 0 and len(text) > max_chars:
        text = text[: max(1, max_chars - 3)].rstrip() + "..."
    return text


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "lesson_id": str(row["lesson_id"]),
        "domain": str(row["domain"]),
        "cue": str(row["cue"]),
        "lesson": str(row["lesson"]),
        "evidence": str(row["evidence"]),
        "source": str(row["source"]),
        "status": str(row["status"]),
        "hit_count": int(row["hit_count"]),
        "tool_name": str(row["tool_name"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "approved_by": str(row["approved_by"]),
        "approved_at": str(row["approved_at"]),
    }


def _format_single_lesson_line(item: Mapping[str, Any]) -> str:
    domain = normalize_domain(str(item.get("domain") or "general"))
    cue = _WHITESPACE_RE.sub(" ", str(item.get("cue") or "")).strip()
    lesson = _WHITESPACE_RE.sub(" ", str(item.get("lesson") or "")).strip()
    return f"- [{domain}] {cue}: {lesson}"


def format_active_lessons_context(
    lessons: Sequence[Mapping[str, Any]],
    *,
    max_items: int = DEFAULT_MAX_INJECTED_LESSONS,
    max_chars: int = DEFAULT_MAX_INJECTED_CHARS,
) -> str:
    """Format active lessons into a concise bounded Markdown section for Assistant's system prompt."""
    if not lessons or max_items <= 0 or max_chars <= 0:
        return ""
    header = "## Operational Lessons"
    if len(header) >= max_chars:
        return ""

    cap_items = max(1, int(max_items))
    lines: list[str] = [header]
    total_len = len(header)
    for item in lessons:
        if len(lines) - 1 >= cap_items:
            break
        if str(item.get("status", "active")) != "active":
            continue
        line = _format_single_lesson_line(item)
        if not line:
            continue
        projected = total_len + 1 + len(line)
        if projected > max_chars:
            remaining = max_chars - total_len - 1
            if len(lines) == 1 and remaining >= 24:
                lines.append(line[: remaining - 3].rstrip() + "...")
                total_len = max_chars
            break
        lines.append(line)
        total_len = projected
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def _merge_evidence(existing: str, incoming: str) -> str:
    old = existing.strip()
    new = incoming.strip()
    if not new:
        return old[:MAX_EVIDENCE_CHARS]
    if not old or new in old:
        return (old or new)[:MAX_EVIDENCE_CHARS]
    combined = f"{old} | {new}"
    if len(combined) <= MAX_EVIDENCE_CHARS:
        return combined
    # Keep the latest evidence while fitting the cap.
    tail = combined[-(MAX_EVIDENCE_CHARS - 3) :].lstrip(" |")
    return f"...{tail}"


def _build_index_markdown(rows: Sequence[Mapping[str, Any]], updated_at: str) -> str:
    active = [r for r in rows if r["status"] == "active"]
    pending = [r for r in rows if r["status"] == "pending"]
    rejected = [r for r in rows if r["status"] == "rejected"]

    lines: list[str] = [
        "# Experience Library Index",
        "",
        f"- Total: {len(rows)}",
        f"- Active: {len(active)}",
        f"- Pending: {len(pending)}",
        f"- Rejected: {len(rejected)}",
        f"- Updated: {updated_at}",
        "",
    ]

    def _append_section(title: str, items: Sequence[Mapping[str, Any]]) -> None:
        lines.append(f"## {title}")
        lines.append("")
        if not items:
            lines.append("_None._")
            lines.append("")
            return
        for item in items:
            tool_part = f" | tool=`{item['tool_name']}`" if item.get("tool_name") else ""
            lines.append(
                f"### {item['lesson_id']} [{item['domain']}] (hits={item['hit_count']}, source={item['source']}{tool_part})"
            )
            lines.append(f"- **Cue:** {item['cue']}")
            lines.append(f"- **Lesson:** {item['lesson']}")
            if item.get("evidence"):
                lines.append(f"- **Evidence:** {item['evidence']}")
            lines.append(f"- **Updated:** {item['updated_at']}")
            lines.append("")

    _append_section("Active Lessons", active)
    _append_section("Pending Drafts", pending)
    _append_section("Rejected Lessons", rejected)
    return "\n".join(lines).rstrip() + "\n"


_INDEX_LOCKS_GUARD = threading.Lock()
_INDEX_LOCKS: dict[Path, threading.Lock] = {}


def _get_index_lock(path: Path) -> threading.Lock:
    resolved = path.resolve()
    with _INDEX_LOCKS_GUARD:
        lock = _INDEX_LOCKS.get(resolved)
        if lock is None:
            lock = threading.Lock()
            _INDEX_LOCKS[resolved] = lock
        return lock


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.stem}.{uuid4().hex}.tmp"
    try:
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


class ExperienceStore:
    """System-scoped, Owner-governed SQLite + FTS5 Experience Library with INDEX.md mirror."""

    def __init__(self, db_path: Path, *, index_path: Path | None = None) -> None:
        self.db_path = Path(db_path)
        self.index_path = index_path or (self.db_path.parent / "experience_library" / "INDEX.md")
        self._schema_ready = False
        self._index_lock = _get_index_lock(self.index_path)

    def _ensure_schema_conn(self, conn: sqlite3.Connection) -> None:
        if self._schema_ready:
            return
        conn.executescript(_EXPERIENCE_SCHEMA_SQL)
        self._schema_ready = True

    def _export_index_conn(self, conn: sqlite3.Connection) -> None:
        with self._index_lock:
            rows = [
                _row_to_dict(r)
                for r in conn.execute(
                    "SELECT * FROM experience_lessons ORDER BY status ASC, hit_count DESC, updated_at DESC"
                ).fetchall()
            ]
            _atomic_write_text(self.index_path, _build_index_markdown(rows, _utc_now_iso()))

    async def record_lesson(
        self,
        *,
        domain: str = "general",
        cue: str,
        lesson: str,
        evidence: str = "",
        source: ExperienceSource = "owner_manual",
        status: ExperienceStatus = "pending",
        tool_name: str = "",
        approved_by: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """Scrub, deduplicate by normalized (domain, cue), persist, and sync INDEX.md."""
        if source not in VALID_SOURCES:
            raise ValueError(f"Unsupported experience source: {source!r}")
        if status not in VALID_STATUSES:
            raise ValueError(f"Unsupported experience status: {status!r}")
        effective_status: ExperienceStatus = "pending" if source == "auto_tool_error" else status

        clean_domain = normalize_domain(domain)
        clean_cue = scrub_experience_text(cue, max_chars=MAX_CUE_CHARS)
        clean_lesson = scrub_experience_text(lesson, max_chars=MAX_LESSON_CHARS)
        clean_evidence = scrub_experience_text(evidence, max_chars=MAX_EVIDENCE_CHARS)
        clean_tool = scrub_experience_text(tool_name, max_chars=MAX_TOOL_NAME_CHARS)
        if not clean_cue:
            raise ValueError("Experience 'cue' cannot be empty after scrubbing.")
        if not clean_lesson:
            raise ValueError("Experience 'lesson' cannot be empty after scrubbing.")

        cue_norm = normalize_cue_key(clean_cue)
        now = _utc_now_iso()
        eff_approved_by = approved_by.strip() if effective_status == "active" else ""
        eff_approved_at = now if effective_status == "active" else ""

        def _update_existing_conn(conn: sqlite3.Connection, existing: sqlite3.Row) -> dict[str, Any]:
            ex = _row_to_dict(existing)
            new_hits = ex["hit_count"] + 1
            merged_evidence = _merge_evidence(ex["evidence"], clean_evidence)
            merged_tool = ex["tool_name"] or clean_tool
            next_status = ex["status"]
            next_lesson = ex["lesson"]
            next_approved_by = ex["approved_by"]
            next_approved_at = ex["approved_at"]

            # Never downgrade an active lesson; auto-capture also preserves rejected decisions.
            if source != "auto_tool_error":
                if ex["status"] != "active":
                    next_lesson = clean_lesson
                    if effective_status == "active":
                        next_status = "active"
                        next_approved_by = eff_approved_by or "owner"
                        next_approved_at = now
            conn.execute(
                """
                UPDATE experience_lessons
                SET lesson = ?, evidence = ?, status = ?, hit_count = ?, tool_name = ?,
                    updated_at = ?, approved_by = ?, approved_at = ?
                WHERE lesson_id = ?
                """,
                (
                    next_lesson,
                    merged_evidence,
                    next_status,
                    new_hits,
                    merged_tool,
                    now,
                    next_approved_by,
                    next_approved_at,
                    ex["lesson_id"],
                ),
            )
            row = conn.execute(
                "SELECT * FROM experience_lessons WHERE lesson_id = ?",
                (ex["lesson_id"],),
            ).fetchone()
            if row is None:
                raise RuntimeError(f"Experience lesson '{ex['lesson_id']}' vanished during update.")
            return _row_to_dict(row)

        def _write() -> tuple[dict[str, Any], bool]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM experience_lessons WHERE domain = ? AND cue_norm = ?",
                    (clean_domain, cue_norm),
                ).fetchone()
                if existing is not None:
                    updated_dict = _update_existing_conn(conn, existing)
                    conn.commit()
                    self._export_index_conn(conn)
                    return updated_dict, False

                lesson_id = f"exp_{uuid4().hex[:10]}"
                try:
                    conn.execute(
                        """
                        INSERT INTO experience_lessons (
                            lesson_id, domain, cue, cue_norm, lesson, evidence,
                            source, status, hit_count, tool_name,
                            created_at, updated_at, approved_by, approved_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
                        """,
                        (
                            lesson_id,
                            clean_domain,
                            clean_cue,
                            cue_norm,
                            clean_lesson,
                            clean_evidence,
                            source,
                            effective_status,
                            clean_tool,
                            now,
                            now,
                            eff_approved_by,
                            eff_approved_at,
                        ),
                    )
                except sqlite3.IntegrityError:
                    raced = conn.execute(
                        "SELECT * FROM experience_lessons WHERE domain = ? AND cue_norm = ?",
                        (clean_domain, cue_norm),
                    ).fetchone()
                    if raced is None:
                        raise
                    updated_dict = _update_existing_conn(conn, raced)
                    conn.commit()
                    self._export_index_conn(conn)
                    return updated_dict, False

                row = conn.execute(
                    "SELECT * FROM experience_lessons WHERE lesson_id = ?",
                    (lesson_id,),
                ).fetchone()
                conn.commit()
                self._export_index_conn(conn)
                if row is None:
                    raise RuntimeError(f"Experience lesson '{lesson_id}' vanished after insert.")
                return _row_to_dict(row), True

        return await run_db(_write)

    async def capture_tool_failure(
        self,
        *,
        tool_name: str,
        outcome: str,
        args_dict: Mapping[str, Any] | None,
        error_text: str,
        exc: BaseException | None = None,
    ) -> dict[str, Any] | None:
        """Auto-capture a pending draft lesson from a non-transient tool error or denial."""
        if outcome not in ("error", "denied"):
            return None
        if is_transient_tool_error(error_text, exc=exc):
            return None

        clean_tool = scrub_experience_text(tool_name, max_chars=MAX_TOOL_NAME_CHARS) or "tool"
        domain = infer_experience_domain(clean_tool)
        raw_error = str(error_text or "").strip()
        # Redact multi-line secrets (e.g. PEM keys) before line splitting or truncation.
        redacted_error = redact_inline_secrets(raw_error) if raw_error else ""
        first_line = redacted_error.splitlines()[0] if redacted_error else outcome
        short_reason = scrub_experience_text(first_line, max_chars=160)
        if not short_reason:
            return None
        error_detail = scrub_experience_text(first_line, max_chars=240)

        cue = f"{clean_tool} ({outcome}): {short_reason}"
        if outcome == "denied":
            lesson = f"Respect policy and access boundaries before calling '{clean_tool}': {short_reason}"
        else:
            lesson = f"Validate arguments and preconditions before calling '{clean_tool}': {short_reason}"
        args_preview = ""
        if args_dict:
            try:
                raw_args = json.dumps(dict(args_dict), ensure_ascii=False, default=str)
            except Exception:  # noqa: BLE001
                raw_args = str(args_dict)
            # Scrub full raw args BEFORE truncating so long PEM/JWT/Bearer/DB URIs are never sliced mid-match.
            args_preview = scrub_experience_text(raw_args, max_chars=240)
        evidence = f"tool={clean_tool} outcome={outcome} args={args_preview} error={error_detail}"
        item, _ = await self.record_lesson(
            domain=domain,
            cue=cue,
            lesson=lesson,
            evidence=evidence,
            source="auto_tool_error",
            status="pending",
            tool_name=clean_tool,
        )
        return item

    async def get_lesson(self, lesson_id: str) -> dict[str, Any] | None:
        clean_id = str(lesson_id or "").strip()
        if not clean_id:
            return None

        def _get() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                row = conn.execute(
                    "SELECT * FROM experience_lessons WHERE lesson_id = ?",
                    (clean_id,),
                ).fetchone()
                return _row_to_dict(row) if row is not None else None

        return await run_db(_get)

    async def list_lessons(
        self,
        *,
        status: str | None = None,
        domain: str | None = None,
        q: str | None = None,
        limit: int = 100,
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        capped = max(1, min(int(limit), 500))
        status_filter = str(status or "").strip().lower() or None
        if status_filter is not None and status_filter not in VALID_STATUSES:
            raise ValueError(f"Invalid status filter: {status!r}")
        domain_filter = normalize_domain(domain) if (domain and domain.strip()) else None
        fts_expr = build_safe_fts_query(q or "") if (q and q.strip()) else ""

        def _list() -> tuple[list[dict[str, Any]], dict[str, int]]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                counts = {"total": 0, "pending": 0, "active": 0, "rejected": 0}
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM experience_lessons GROUP BY status"
                ).fetchall():
                    st = str(row["status"])
                    cnt = int(row["cnt"])
                    counts["total"] += cnt
                    if st in counts:
                        counts[st] = cnt

                where: list[str] = []
                params: list[Any] = []
                if status_filter is not None:
                    where.append("l.status = ?")
                    params.append(status_filter)
                if domain_filter is not None:
                    where.append("l.domain = ?")
                    params.append(domain_filter)

                if fts_expr:
                    where.append("experience_lessons_fts MATCH ?")
                    params.append(fts_expr)
                    where_sql = f"WHERE {' AND '.join(where)}"
                    sql = (
                        "SELECT l.* FROM experience_lessons_fts AS f "
                        "JOIN experience_lessons AS l ON l.id = f.rowid "
                        f"{where_sql} "
                        "ORDER BY bm25(experience_lessons_fts), l.hit_count DESC, l.updated_at DESC "
                        "LIMIT ?"
                    )
                else:
                    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
                    sql = (
                        f"SELECT l.* FROM experience_lessons AS l {where_sql} "
                        "ORDER BY l.updated_at DESC, l.id DESC LIMIT ?"
                    )
                params.append(capped)
                rows = [_row_to_dict(r) for r in conn.execute(sql, params).fetchall()]
                return rows, counts

        return await run_db(_list)

    async def update_lesson(
        self,
        lesson_id: str,
        *,
        domain: str | None = None,
        cue: str | None = None,
        lesson: str | None = None,
        evidence: str | None = None,
        tool_name: str | None = None,
    ) -> dict[str, Any] | None:
        clean_id = str(lesson_id or "").strip()
        if not clean_id:
            return None
        now = _utc_now_iso()

        def _update() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                row = conn.execute(
                    "SELECT * FROM experience_lessons WHERE lesson_id = ?",
                    (clean_id,),
                ).fetchone()
                if row is None:
                    return None
                ex = _row_to_dict(row)
                next_domain = normalize_domain(domain) if domain is not None else ex["domain"]
                next_cue = scrub_experience_text(cue, max_chars=MAX_CUE_CHARS) if cue is not None else ex["cue"]
                next_lesson = (
                    scrub_experience_text(lesson, max_chars=MAX_LESSON_CHARS)
                    if lesson is not None
                    else ex["lesson"]
                )
                next_evidence = (
                    scrub_experience_text(evidence, max_chars=MAX_EVIDENCE_CHARS)
                    if evidence is not None
                    else ex["evidence"]
                )
                next_tool = (
                    scrub_experience_text(tool_name, max_chars=MAX_TOOL_NAME_CHARS)
                    if tool_name is not None
                    else ex["tool_name"]
                )
                if not next_cue:
                    raise ValueError("Experience 'cue' cannot be empty after scrubbing.")
                if not next_lesson:
                    raise ValueError("Experience 'lesson' cannot be empty after scrubbing.")

                next_cue_norm = normalize_cue_key(next_cue)
                try:
                    conn.execute(
                        """
                        UPDATE experience_lessons
                        SET domain = ?, cue = ?, cue_norm = ?, lesson = ?, evidence = ?,
                            tool_name = ?, updated_at = ?
                        WHERE lesson_id = ?
                        """,
                        (
                            next_domain,
                            next_cue,
                            next_cue_norm,
                            next_lesson,
                            next_evidence,
                            next_tool,
                            now,
                            clean_id,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(
                        "Another lesson already exists with the same normalized domain and cue."
                    ) from exc

                updated = conn.execute(
                    "SELECT * FROM experience_lessons WHERE lesson_id = ?",
                    (clean_id,),
                ).fetchone()
                conn.commit()
                self._export_index_conn(conn)
                return _row_to_dict(updated) if updated is not None else None

        return await run_db(_update)

    async def approve_lesson(self, lesson_id: str, *, approved_by: str) -> dict[str, Any] | None:
        clean_id = str(lesson_id or "").strip()
        if not clean_id:
            return None
        now = _utc_now_iso()
        actor = approved_by.strip() or "owner"

        def _approve() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                cur = conn.execute(
                    """
                    UPDATE experience_lessons
                    SET status = 'active', approved_by = ?, approved_at = ?, updated_at = ?
                    WHERE lesson_id = ?
                    """,
                    (actor, now, now, clean_id),
                )
                if cur.rowcount == 0:
                    return None
                row = conn.execute(
                    "SELECT * FROM experience_lessons WHERE lesson_id = ?",
                    (clean_id,),
                ).fetchone()
                conn.commit()
                self._export_index_conn(conn)
                return _row_to_dict(row) if row is not None else None

        return await run_db(_approve)

    async def reject_lesson(self, lesson_id: str) -> dict[str, Any] | None:
        clean_id = str(lesson_id or "").strip()
        if not clean_id:
            return None
        now = _utc_now_iso()

        def _reject() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                cur = conn.execute(
                    """
                    UPDATE experience_lessons
                    SET status = 'rejected', updated_at = ?
                    WHERE lesson_id = ?
                    """,
                    (now, clean_id),
                )
                if cur.rowcount == 0:
                    return None
                row = conn.execute(
                    "SELECT * FROM experience_lessons WHERE lesson_id = ?",
                    (clean_id,),
                ).fetchone()
                conn.commit()
                self._export_index_conn(conn)
                return _row_to_dict(row) if row is not None else None

        return await run_db(_reject)

    async def delete_lesson(self, lesson_id: str) -> bool:
        clean_id = str(lesson_id or "").strip()
        if not clean_id:
            return False

        def _delete() -> bool:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                cur = conn.execute(
                    "DELETE FROM experience_lessons WHERE lesson_id = ?",
                    (clean_id,),
                )
                conn.commit()
                if cur.rowcount > 0:
                    self._export_index_conn(conn)
                    return True
                return False

        return await run_db(_delete)

    async def select_active_lessons_for_turn(
        self,
        query: str,
        active_domains: Sequence[str] | None = None,
        *,
        max_items: int = DEFAULT_MAX_INJECTED_LESSONS,
        max_chars: int = DEFAULT_MAX_INJECTED_CHARS,
    ) -> list[dict[str, Any]]:
        """Retrieve up to max_items active lessons matching active_domains + FTS5 query within max_chars."""
        cap_items = max(1, min(int(max_items), DEFAULT_MAX_INJECTED_LESSONS))
        cap_chars = max(64, int(max_chars))
        norm_domains = sorted({normalize_domain(d) for d in (active_domains or ()) if str(d).strip()})
        allowed_domains = sorted({*norm_domains, "general"}) if norm_domains else []
        fts_expr = build_safe_fts_query(query or "")

        def _select() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                self._ensure_schema_conn(conn)
                candidates: list[dict[str, Any]] = []
                seen_ids: set[str] = set()

                if fts_expr:
                    if allowed_domains:
                        placeholders = ",".join("?" for _ in allowed_domains)
                        rows = conn.execute(
                            f"""
                            SELECT l.* FROM experience_lessons_fts AS f
                            JOIN experience_lessons AS l ON l.id = f.rowid
                            WHERE l.status = 'active'
                              AND l.domain IN ({placeholders})
                              AND experience_lessons_fts MATCH ?
                            ORDER BY bm25(experience_lessons_fts), l.hit_count DESC, l.updated_at DESC
                            LIMIT ?
                            """,
                            (*allowed_domains, fts_expr, cap_items * 2),
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            """
                            SELECT l.* FROM experience_lessons_fts AS f
                            JOIN experience_lessons AS l ON l.id = f.rowid
                            WHERE l.status = 'active'
                              AND experience_lessons_fts MATCH ?
                            ORDER BY bm25(experience_lessons_fts), l.hit_count DESC, l.updated_at DESC
                            LIMIT ?
                            """,
                            (fts_expr, cap_items * 2),
                        ).fetchall()
                    for r in rows:
                        item = _row_to_dict(r)
                        if item["lesson_id"] not in seen_ids:
                            seen_ids.add(item["lesson_id"])
                            candidates.append(item)

                # If FTS5 had no token match (e.g. cross-language paraphrase), fall back to active tool domains.
                if not candidates and norm_domains:
                    placeholders = ",".join("?" for _ in norm_domains)
                    rows = conn.execute(
                        f"""
                        SELECT * FROM experience_lessons
                        WHERE status = 'active' AND domain IN ({placeholders})
                        ORDER BY hit_count DESC, updated_at DESC
                        LIMIT ?
                        """,
                        (*norm_domains, cap_items * 2),
                    ).fetchall()
                    for r in rows:
                        item = _row_to_dict(r)
                        if item["lesson_id"] not in seen_ids:
                            seen_ids.add(item["lesson_id"])
                            candidates.append(item)

                selected: list[dict[str, Any]] = []
                header_len = len("## Operational Lessons")
                running_len = header_len
                for item in candidates:
                    if len(selected) >= cap_items:
                        break
                    line_len = len(_format_single_lesson_line(item))
                    projected = running_len + 1 + line_len
                    if projected > cap_chars:
                        if not selected and cap_chars - header_len - 1 >= 24:
                            selected.append(item)
                        break
                    selected.append(item)
                    running_len = projected
                return selected

        return await run_db(_select)

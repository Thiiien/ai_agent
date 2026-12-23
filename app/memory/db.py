from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT '',
    is_owner INTEGER NOT NULL DEFAULT 0,
    token_hash TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_users_token_hash
    ON users(token_hash);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    state_json TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    turn_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user_updated
    ON sessions(user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    due_date TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_user_status
    ON tasks(user_id, status, due_date);

CREATE TABLE IF NOT EXISTS user_profiles (
    user_id TEXT PRIMARY KEY,
    profile_text TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    fact TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_user
    ON memories(user_id, created_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    fact,
    category,
    content='memories',
    content_rowid='id',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, fact, category)
    VALUES (new.id, new.fact, new.category);
END;

CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, fact, category)
    VALUES ('delete', old.id, old.fact, old.category);
END;

CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, fact, category)
    VALUES ('delete', old.id, old.fact, old.category);
    INSERT INTO memories_fts(rowid, fact, category)
    VALUES (new.id, new.fact, new.category);
END;

CREATE TABLE IF NOT EXISTS knowledge_documents (
    doc_id TEXT PRIMARY KEY,
    source_path TEXT NOT NULL,
    display_source TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'private',
    allowed_users_json TEXT NOT NULL DEFAULT '[]',
    content_hash TEXT NOT NULL,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    ingested_at TEXT NOT NULL,
    UNIQUE(owner_id, source_path)
);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chunk_id TEXT NOT NULL UNIQUE,
    doc_id TEXT NOT NULL REFERENCES knowledge_documents(doc_id) ON DELETE CASCADE,
    section TEXT NOT NULL,
    content TEXT NOT NULL,
    parent_id TEXT NOT NULL DEFAULT '',
    parent_content TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_doc
    ON knowledge_chunks(doc_id);

CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_chunks_fts USING fts5(
    content,
    section,
    content='knowledge_chunks',
    content_rowid='id',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS knowledge_chunks_ai AFTER INSERT ON knowledge_chunks BEGIN
    INSERT INTO knowledge_chunks_fts(rowid, content, section)
    VALUES (new.id, new.content, new.section);
END;

CREATE TRIGGER IF NOT EXISTS knowledge_chunks_ad AFTER DELETE ON knowledge_chunks BEGIN
    INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts, rowid, content, section)
    VALUES ('delete', old.id, old.content, old.section);
END;

CREATE TRIGGER IF NOT EXISTS knowledge_chunks_au AFTER UPDATE ON knowledge_chunks BEGIN
    INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts, rowid, content, section)
    VALUES ('delete', old.id, old.content, old.section);
    INSERT INTO knowledge_chunks_fts(rowid, content, section)
    VALUES (new.id, new.content, new.section);
END;

CREATE TABLE IF NOT EXISTS pending_approvals (
    approval_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    risk_tier TEXT NOT NULL,
    requires_owner INTEGER NOT NULL DEFAULT 0,
    taint_source TEXT NOT NULL DEFAULT '',
    companion_device_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    decision_reason TEXT NOT NULL DEFAULT '',
    approval_receipt_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_approvals_session_status
    ON pending_approvals(session_id, status);

CREATE TABLE IF NOT EXISTS system_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS device_bridges (
    bridge_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    bridge_token TEXT NOT NULL DEFAULT '',
    webhook_secret_hash TEXT NOT NULL DEFAULT '',
    is_enabled INTEGER NOT NULL DEFAULT 1,
    supports_schedules INTEGER NOT NULL DEFAULT 0,
    supports_onboarding INTEGER NOT NULL DEFAULT 0,
    discovery_hints_json TEXT NOT NULL DEFAULT '[]',
    last_sync_at TEXT NOT NULL DEFAULT '',
    last_health_status TEXT NOT NULL DEFAULT 'unknown',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS connected_devices (
    device_id TEXT PRIMARY KEY,
    bridge_id TEXT NOT NULL REFERENCES device_bridges(bridge_id) ON DELETE CASCADE,
    external_id TEXT NOT NULL,
    name TEXT NOT NULL,
    area TEXT NOT NULL DEFAULT '',
    control_type TEXT NOT NULL DEFAULT 'sensor',
    state TEXT NOT NULL DEFAULT 'unknown',
    attributes_json TEXT NOT NULL DEFAULT '{}',
    default_risk_tier TEXT NOT NULL DEFAULT 'low',
    risk_tier_override TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(bridge_id, external_id)
);
CREATE INDEX IF NOT EXISTS idx_connected_devices_bridge
    ON connected_devices(bridge_id);

CREATE TABLE IF NOT EXISTS bridge_access_policies (
    user_id TEXT PRIMARY KEY,
    bridge_ids_json TEXT NOT NULL DEFAULT '[]',
    areas_json TEXT NOT NULL DEFAULT '[]',
    device_ids_json TEXT NOT NULL DEFAULT '[]',
    risk_tier_overrides_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bridge_alert_events (
    alert_id TEXT PRIMARY KEY,
    bridge_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    recipient_users_json TEXT NOT NULL DEFAULT '["owner"]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bridge_alerts_created
    ON bridge_alert_events(created_at DESC);

CREATE TABLE IF NOT EXISTS companion_devices (
    device_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    device_name TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL,
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    is_revoked INTEGER NOT NULL DEFAULT 0,
    last_seen_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_companion_devices_user
    ON companion_devices(user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS scheduled_routines (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'prompt',
    prompt TEXT NOT NULL DEFAULT '',
    schedule_type TEXT NOT NULL,
    schedule_value TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'Asia/Ho_Chi_Minh',
    status TEXT NOT NULL DEFAULT 'active',
    next_run_at TEXT NOT NULL DEFAULT '',
    last_run_at TEXT NOT NULL DEFAULT '',
    station_id TEXT NOT NULL DEFAULT '',
    allow_personal_spoken_digest INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scheduled_routines_due
    ON scheduled_routines(status, next_run_at);
CREATE INDEX IF NOT EXISTS idx_scheduled_routines_user
    ON scheduled_routines(user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS routine_run_logs (
    id TEXT PRIMARY KEY,
    routine_id TEXT NOT NULL REFERENCES scheduled_routines(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    trigger TEXT NOT NULL DEFAULT 'scheduled',
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    output_preview TEXT NOT NULL DEFAULT '',
    full_output TEXT NOT NULL DEFAULT '',
    spoken_text TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_routine_run_logs_routine
    ON routine_run_logs(routine_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_routine_run_logs_user
    ON routine_run_logs(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS oauth_client_configs (
    provider TEXT PRIMARY KEY,
    encrypted_config TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS external_connectors (
    user_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    account_email TEXT NOT NULL DEFAULT '',
    scopes_json TEXT NOT NULL DEFAULT '[]',
    encrypted_tokens TEXT NOT NULL DEFAULT '',
    token_expires_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'disconnected',
    connected_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    last_error TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, provider)
);
CREATE INDEX IF NOT EXISTS idx_external_connectors_provider
    ON external_connectors(provider, status);

CREATE TABLE IF NOT EXISTS desktop_automation_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 0,
    allowed_apps_json TEXT NOT NULL DEFAULT '[]',
    binary_path TEXT NOT NULL DEFAULT '',
    session_name TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    last_kill_switch_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS desktop_node_pairings (
    code_hash TEXT PRIMARY KEY,
    node_name TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'owner',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT NOT NULL DEFAULT '',
    node_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_desktop_node_pairings_expires
    ON desktop_node_pairings(expires_at);

CREATE TABLE IF NOT EXISTS desktop_nodes (
    node_id TEXT PRIMARY KEY,
    owner_user_id TEXT NOT NULL DEFAULT 'owner',
    name TEXT NOT NULL DEFAULT '',
    hostname TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    token_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    binary_available INTEGER NOT NULL DEFAULT 0,
    driver_healthy INTEGER,
    driver_error TEXT,
    last_seen_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    revoked_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_desktop_nodes_status
    ON desktop_nodes(status, created_at DESC);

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

CREATE TABLE IF NOT EXISTS harness_regression_cases (
    case_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    domain TEXT NOT NULL DEFAULT 'general',
    user_message TEXT NOT NULL,
    expected_tool TEXT NOT NULL DEFAULT '',
    must_include TEXT NOT NULL DEFAULT '',
    must_not_include TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL DEFAULT 'owner',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_harness_regression_cases_enabled
    ON harness_regression_cases(enabled, updated_at DESC);

CREATE TABLE IF NOT EXISTS harness_proposals (
    proposal_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending_review',
    mode TEXT NOT NULL DEFAULT 'dry_run_mock',
    target_files_json TEXT NOT NULL DEFAULT '[]',
    unified_diff TEXT NOT NULL DEFAULT '',
    proposed_contents_json TEXT NOT NULL DEFAULT '{}',
    backup_contents_json TEXT NOT NULL DEFAULT '{}',
    baseline_score_json TEXT NOT NULL DEFAULT '{}',
    probe_score_json TEXT NOT NULL DEFAULT '{}',
    security_invariants_ok INTEGER NOT NULL DEFAULT 0,
    security_notes TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    lesson_ids_json TEXT NOT NULL DEFAULT '[]',
    trigger TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    reviewed_by TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT NOT NULL DEFAULT '',
    applied_at TEXT NOT NULL DEFAULT '',
    rolled_back_at TEXT NOT NULL DEFAULT '',
    review_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_harness_proposals_status_created
    ON harness_proposals(status, created_at DESC);

CREATE TABLE IF NOT EXISTS harness_optimizer_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 0,
    cron_expr TEXT NOT NULL DEFAULT '0 3 * * *',
    timezone TEXT NOT NULL DEFAULT 'Asia/Ho_Chi_Minh',
    mode TEXT NOT NULL DEFAULT 'dry_run_mock',
    timeout_seconds INTEGER NOT NULL DEFAULT 300,
    last_run_at TEXT NOT NULL DEFAULT '',
    last_status TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
"""


def connect_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def init_db(db_path: Path) -> None:
    with connect_db(db_path) as conn:
        conn.executescript(_SCHEMA_SQL)
        cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(knowledge_chunks)").fetchall()
        }
        migrated = False
        if "parent_id" not in cols:
            conn.execute(
                "ALTER TABLE knowledge_chunks ADD COLUMN parent_id TEXT NOT NULL DEFAULT ''"
            )
            migrated = True
        if "parent_content" not in cols:
            conn.execute(
                "ALTER TABLE knowledge_chunks ADD COLUMN parent_content TEXT NOT NULL DEFAULT ''"
            )
            migrated = True
        if migrated:
            conn.execute("INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts) VALUES('rebuild')")
        appr_cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(pending_approvals)").fetchall()
        }
        if "taint_source" not in appr_cols:
            conn.execute(
                "ALTER TABLE pending_approvals ADD COLUMN taint_source TEXT NOT NULL DEFAULT ''"
            )
        if "companion_device_id" not in appr_cols:
            conn.execute(
                "ALTER TABLE pending_approvals ADD COLUMN companion_device_id TEXT NOT NULL DEFAULT ''"
            )
        bridge_cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(device_bridges)").fetchall()
        }
        if "supports_schedules" not in bridge_cols:
            conn.execute(
                "ALTER TABLE device_bridges ADD COLUMN supports_schedules INTEGER NOT NULL DEFAULT 0"
            )
        if "supports_onboarding" not in bridge_cols:
            conn.execute(
                "ALTER TABLE device_bridges ADD COLUMN supports_onboarding INTEGER NOT NULL DEFAULT 0"
            )
        if "discovery_hints_json" not in bridge_cols:
            conn.execute(
                "ALTER TABLE device_bridges ADD COLUMN discovery_hints_json TEXT NOT NULL DEFAULT '[]'"
            )
        conn.commit()


async def run_db(fn: Callable[..., T], *args: Any) -> T:
    return await asyncio.to_thread(fn, *args)

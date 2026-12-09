from pathlib import Path

import pytest

from app.memory.db import connect_db, init_db
from app.security.access_policy import (
    Principal,
    can_read_document,
    list_authorized_doc_ids,
    normalize_access_policy,
)


def test_access_policy_matrix_across_private_restricted_and_public() -> None:
    owner = Principal.from_user_id("owner")
    alice = Principal.from_user_id("alice")
    bob = Principal.from_user_id("bob")

    # Private: only owner_id can read
    assert can_read_document(owner, "owner", "private", []) is True
    assert can_read_document(alice, "owner", "private", []) is False
    assert can_read_document(owner, "alice", "private", []) is False

    # Restricted: owner_id + listed allowed_users only
    _, vis, allowed = normalize_access_policy("owner", "restricted", ["alice", "owner", "alice"])
    assert vis == "restricted"
    assert allowed == ["alice"]
    assert can_read_document(owner, "owner", vis, allowed) is True
    assert can_read_document(alice, "owner", vis, allowed) is True
    assert can_read_document(bob, "owner", vis, allowed) is False

    # Public: every authenticated user can read
    assert can_read_document(bob, "owner", "public", []) is True

    with pytest.raises(ValueError):
        normalize_access_policy("owner", "secret_level", [])


def test_list_authorized_doc_ids_against_sqlite(tmp_path: Path) -> None:
    db_path = tmp_path / "ai_agent.db"
    init_db(db_path)
    with connect_db(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS knowledge_documents (
                doc_id TEXT PRIMARY KEY,
                source_path TEXT NOT NULL,
                display_source TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                visibility TEXT NOT NULL DEFAULT 'private',
                allowed_users_json TEXT NOT NULL DEFAULT '[]',
                content_hash TEXT NOT NULL,
                chunk_count INTEGER NOT NULL DEFAULT 0,
                ingested_at TEXT NOT NULL
            );
            INSERT INTO knowledge_documents VALUES
                ('d_priv', 'p1', 'p1', 'owner', 'private', '[]', 'h1', 1, 'now'),
                ('d_rest', 'p2', 'p2', 'owner', 'restricted', '["alice"]', 'h2', 1, 'now'),
                ('d_pub',  'p3', 'p3', 'owner', 'public', '[]', 'h3', 1, 'now');
            """
        )
        conn.commit()

        assert list_authorized_doc_ids(conn, Principal.from_user_id("owner")) == {
            "d_priv",
            "d_rest",
            "d_pub",
        }
        assert list_authorized_doc_ids(conn, Principal.from_user_id("alice")) == {
            "d_rest",
            "d_pub",
        }
        assert list_authorized_doc_ids(conn, Principal.from_user_id("bob")) == {"d_pub"}

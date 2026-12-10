from __future__ import annotations

import json
from pathlib import Path

import chromadb
import pytest

from app.core.config import Settings
from app.memory.db import connect_db, init_db
from app.memory.memory_store import MemoryStore
from app.rag.ingestor import KnowledgeIngestor
from app.security.receipts import verify_receipt_chain
from app.security.reset_owner_key import reset_owner_key_cli
from app.security.user_store import UserStore


async def _fake_embed(texts: list[str]) -> list[list[float]]:
    return [[0.25, 0.5, 0.75] for _ in texts]


async def test_user_store_bootstrap_hashing_disable_and_cli_reset(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    settings = Settings(_env_file=None, data_dir=data_dir, sandbox_dir=sandbox_dir)
    settings.ensure_data_dirs()
    db_path = data_dir / "ai_agent.db"
    store = UserStore(db_path)

    assert await store.has_any_configured_tokens({}) is False
    assert await store.has_owner_credential({}) is False

    with pytest.raises(ValueError, match="at least 12"):
        await store.bootstrap_owner_token("short")

    owner_tok = await store.bootstrap_owner_token(env_tokens={})
    assert owner_tok.startswith("ag_")
    assert await store.has_any_configured_tokens({}) is True
    assert await store.has_owner_credential({}) is True

    with pytest.raises(PermissionError):
        await store.bootstrap_owner_token(env_tokens={})

    # Verify raw token is NEVER stored in SQLite
    with connect_db(db_path) as conn:
        row = conn.execute("SELECT token_hash FROM users WHERE user_id = 'owner'").fetchone()
        assert row is not None
        assert row["token_hash"] != owner_tok
        assert len(row["token_hash"]) == 64

    owner_principal = await store.authenticate_token(owner_tok, {})
    assert owner_principal is not None and owner_principal.is_owner is True
    assert await store.authenticate_token("wrong_token_value", {}) is None

    # Create regular user, test disable blocking both DB and env tokens, and block disabling owner
    created, alice_tok = await store.create_user("alice", display_name="Alice Nguyen", sandbox_dir=sandbox_dir)
    assert created["user_id"] == "alice"
    assert (sandbox_dir / "alice").is_dir()

    alice_p = await store.authenticate_token(alice_tok, {"env_alice_tok": "alice"})
    assert alice_p is not None and alice_p.user_id == "alice" and alice_p.is_owner is False

    await store.update_user("alice", is_active=False)
    assert await store.authenticate_token(alice_tok, {"env_alice_tok": "alice"}) is None
    assert await store.authenticate_token("env_alice_tok", {"env_alice_tok": "alice"}) is None

    with pytest.raises(ValueError, match="Cannot disable"):
        await store.update_user("owner", is_active=False)

    # CLI reset rotates owner key and appends valid Ed25519 receipt
    rotated_owner = await reset_owner_key_cli(settings=settings)
    assert rotated_owner != owner_tok
    assert await store.authenticate_token(owner_tok, {}) is None
    assert (await store.authenticate_token(rotated_owner, {})) is not None

    audit = verify_receipt_chain(data_dir / "audit_receipts.jsonl")
    assert audit["valid"] is True
    assert audit["verified_receipts"] == 1


async def test_delete_user_cascade_cleans_sqlite_chroma_sandbox_and_restricted_acl(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    sandbox_dir = data_dir / "workspace_sandbox"
    uploads_dir = data_dir / "knowledge_uploads"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        sandbox_dir=sandbox_dir,
        ALLOWED_INGEST_DIRS=str(uploads_dir),
    )
    settings.ensure_data_dirs()
    db_path = data_dir / "ai_agent.db"
    init_db(db_path)

    chroma_client = chromadb.PersistentClient(path=str(tmp_path / "chroma_test"))
    ingestor = KnowledgeIngestor(settings, chroma_client=chroma_client, embed_fn=_fake_embed)
    store = UserStore(db_path)
    mem_store = MemoryStore(db_path)

    await store.create_user("bob", sandbox_dir=sandbox_dir)
    await mem_store.remember_fact("bob", "pref", "Bob likes concise logs")
    bob_note = sandbox_dir / "bob" / "note.md"
    bob_note.write_text("# Bob Note\nBob private note", encoding="utf-8")
    await ingestor.ingest_file(bob_note, owner_id="bob", visibility="private")

    shared_doc = uploads_dir / "shared.md"
    shared_doc.write_text("# Shared\nTeam shared spec", encoding="utf-8")
    await ingestor.ingest_file(
        shared_doc,
        owner_id="owner",
        visibility="restricted",
        allowed_users=["alice", "bob"],
    )

    with pytest.raises(ValueError, match="Cannot delete the Owner"):
        await store.delete_user_cascade("owner", ingestor=ingestor, sandbox_dir=sandbox_dir)

    purged = await store.delete_user_cascade("bob", ingestor=ingestor, sandbox_dir=sandbox_dir)
    assert purged["users"] == 1
    assert purged["memories"] == 1
    assert purged["documents"] == 1
    assert not (sandbox_dir / "bob").exists()

    with connect_db(db_path) as conn:
        row = conn.execute(
            "SELECT allowed_users_json FROM knowledge_documents WHERE owner_id = 'owner'"
        ).fetchone()
        assert row is not None
        assert json.loads(row["allowed_users_json"]) == ["alice"]

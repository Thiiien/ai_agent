from pathlib import Path

from app.memory.db import init_db
from app.memory.memory_store import MAX_FACT_CHARS, MAX_PROFILE_CHARS, MemoryStore


async def test_memory_store_fts5_vietnamese_dedup_and_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "ai_agent.db"
    init_db(db_path)
    store = MemoryStore(db_path)

    # Profile cap & per-user isolation
    saved_profile = await store.upsert_profile("owner", "Backend Dev " * 100)
    assert len(saved_profile) <= MAX_PROFILE_CHARS
    assert await store.get_profile("alice") == ""

    # Episodic facts + deduplication (Context Poisoning guard)
    id1, created1 = await store.remember_fact(
        "owner", "tech_stack", "Tôi thích code Python 3.13 với FastAPI trên Windows."
    )
    assert created1 is True
    id_dup, created_dup = await store.remember_fact(
        "owner", "tech_stack", "  tôi thích code python 3.13 với fastapi trên windows.  "
    )
    assert created_dup is False
    assert id_dup == id1

    long_id, _ = await store.remember_fact("owner", "note", "X" * 1000)
    listed = await store.list_facts("owner")
    long_row = next(r for r in listed if r["id"] == long_id)
    assert len(long_row["fact"]) == MAX_FACT_CHARS

    # Vietnamese + punctuation FTS5 search never raises OperationalError
    hits = await store.recall_facts("owner", "FastAPI/Python-3.13? trên Windows!")
    assert any(h["id"] == id1 for h in hits)

    # Alice cannot recall or delete Owner's memories
    assert await store.recall_facts("alice", "FastAPI Windows") == []
    assert await store.forget_fact("alice", id1) is False

    # Right to Forget for Owner
    assert await store.forget_fact("owner", id1) is True
    assert not any(h["id"] == id1 for h in await store.list_facts("owner"))

from pathlib import Path

from app.memory.db import connect_db, init_db, run_db


async def test_init_db_sets_wal_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "ai_agent.db"
    await run_db(init_db, db_path)
    await run_db(init_db, db_path)

    def _inspect() -> tuple[str, list[str]]:
        with connect_db(db_path) as conn:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            tables = [
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
            return str(mode).lower(), tables

    mode, tables = await run_db(_inspect)
    assert mode == "wal"
    assert "sessions" in tables

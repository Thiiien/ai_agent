from pathlib import Path

import chromadb

from app.core.config import Settings
from app.memory.db import init_db
from app.rag.ingestor import KnowledgeIngestor
from app.rag.retriever import KnowledgeRetriever
from app.security.access_policy import Principal


async def _semantic_embed(texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for text in texts:
        low = text.lower()
        if any(k in low for k in ("lương", "salary", "bí mật")):
            vectors.append([1.0, 0.01, 0.01])
        elif any(k in low for k in ("nhánh", "branch", "git")):
            vectors.append([0.01, 1.0, 0.01])
        else:
            vectors.append([0.01, 0.01, 1.0])
    return vectors


async def test_hybrid_rrf_multilingual_and_pre_llm_acl_isolation(tmp_path: Path) -> None:
    uploads = tmp_path / "data" / "knowledge_uploads"
    uploads.mkdir(parents=True)
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        ALLOWED_INGEST_DIRS=str(uploads),
    )
    settings.ensure_data_dirs()
    init_db(settings.data_dir / "ai_agent.db")

    ingestor = KnowledgeIngestor(
        settings,
        embed_fn=_semantic_embed,
    )
    retriever = KnowledgeRetriever(ingestor)

    # 1. Owner private document
    priv_doc = uploads / "salary-2026.md"
    priv_doc.write_text("# Bảng lương\nMức lương bí mật năm 2026 là 9999.", encoding="utf-8")
    await ingestor.ingest_file(priv_doc, owner_id="owner", visibility="private")

    # 2. Restricted document shared ONLY with alice (English body, queried in Vietnamese!)
    team_doc = uploads / "git-workflow.md"
    team_doc.write_text(
        "# Git Standard\nUse feature/branch-name convention for every PR.",
        encoding="utf-8",
    )
    await ingestor.ingest_file(
        team_doc,
        owner_id="owner",
        visibility="restricted",
        allowed_users=["alice"],
    )

    # 3. Public document containing an exact technical code for FTS5
    pub_doc = uploads / "runbook.md"
    pub_doc.write_text(
        "# Vận hành\nKhi gặp mã lỗi ERR_SQLITE_BUSY_7788 hãy kiểm tra WAL.",
        encoding="utf-8",
    )
    await ingestor.ingest_file(pub_doc, owner_id="owner", visibility="public")

    owner = Principal.from_user_id("owner")
    alice = Principal.from_user_id("alice")
    bob = Principal.from_user_id("bob")

    # Owner retrieves private document
    owner_hits = await retriever.search("Mức lương bí mật", owner)
    assert any("salary-2026.md" in h.source for h in owner_hits)

    # Alice gets ZERO chunks from Owner's private document (invisible pre-LLM!)
    alice_priv = await retriever.search("Mức lương bí mật 9999", alice)
    assert all("salary-2026.md" not in h.source for h in alice_priv)

    # Alice retrieves restricted English doc using a Vietnamese semantic query (0 shared words!)
    alice_git = await retriever.search("quy ước đặt tên nhánh", alice)
    assert any(h.source == "git-workflow.md" for h in alice_git)

    # Bob CANNOT retrieve restricted doc shared only with Alice, even with exact keywords
    bob_git = await retriever.search("feature/branch-name convention", bob)
    assert all("git-workflow.md" not in h.source for h in bob_git)

    # Bob CAN retrieve public runbook by exact error code via FTS5
    bob_pub = await retriever.search("ERR_SQLITE_BUSY_7788", bob)
    assert len(bob_pub) >= 1
    assert bob_pub[0].source == "runbook.md"

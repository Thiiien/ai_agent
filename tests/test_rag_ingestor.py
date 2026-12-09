from pathlib import Path

import chromadb
import pytest

from app.core.config import Settings
from app.memory.db import init_db
from app.rag.ingestor import KnowledgeIngestor


def _write_minimal_pdf_with_text(pdf_path: Path, text: str) -> None:
    """Create a valid 1-page PDF containing extractable ASCII text without extra deps."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("latin-1")
        + stream
        + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    buf.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "latin-1"
        )
    )
    pdf_path.write_bytes(bytes(buf))


async def test_ingestor_md_txt_pdf_idempotency_removal_and_whitelist(tmp_path: Path) -> None:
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

    embed_calls = 0

    async def _fake_embed(texts: list[str]) -> list[list[float]]:
        nonlocal embed_calls
        embed_calls += 1
        return [[0.25, 0.5, 0.75, float(i + 1)] for i in range(len(texts))]

    ingestor = KnowledgeIngestor(
        settings,
        embed_fn=_fake_embed,
    )

    md_file = uploads / "architecture.md"
    md_file.write_text("# Tổng quan\nKiến trúc RAG tiếng Việt.\n## Bảo mật\nLọc trước LLM.", encoding="utf-8")
    txt_file = uploads / "notes.txt"
    txt_file.write_text("Mã lỗi hệ thống ERR_ACL_403_PRE_LLM.", encoding="utf-8")
    pdf_file = uploads / "spec.pdf"
    _write_minimal_pdf_with_text(pdf_file, "PDF Specification Content v1")

    batch = await ingestor.ingest_path(uploads, owner_id="owner", visibility="private")
    assert len(batch["documents"]) == 3
    assert batch["total_chunks"] >= 4
    calls_after_first = embed_calls
    assert calls_after_first == 3

    # Re-ingesting unchanged files is idempotent and makes 0 embedding calls
    again = await ingestor.ingest_file(md_file, owner_id="owner", visibility="private")
    assert again["skipped"] is True
    assert embed_calls == calls_after_first

    # Reject paths outside ALLOWED_INGEST_DIRS and sensitive .env files
    outside = tmp_path / "secret.md"
    outside.write_text("Mật", encoding="utf-8")
    with pytest.raises(PermissionError):
        await ingestor.ingest_file(outside)

    env_in_uploads = uploads / ".env"
    env_in_uploads.write_text("SECRET=1", encoding="utf-8")
    with pytest.raises(PermissionError):
        await ingestor.ingest_file(env_in_uploads)

    # Removing document deletes chunks from both SQLite and ChromaDB
    before_count = ingestor.get_collection().count()
    removed = await ingestor.remove_document_by_path("owner", txt_file)
    assert removed is True
    assert ingestor.get_collection().count() < before_count

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import chromadb
from pypdf import PdfReader

from app.core.config import Settings
from app.core.llm_client import embed_texts
from app.memory.db import connect_db, run_db
from app.security.access_policy import Visibility, normalize_access_policy
from app.tools.sandbox import is_sensitive_path, resolve_allowed_ingest_path

SUPPORTED_INGEST_SUFFIXES = frozenset({".md", ".txt", ".pdf", ".json", ".csv"})
CHUNK_MAX_CHARS = 700
CHUNK_OVERLAP_CHARS = 100
COLLECTION_NAME = "knowledge_base"
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+)$")

EmbedFn = Callable[[list[str]], Awaitable[list[list[float]]]]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slugify_section(title: str) -> str:
    compact = re.sub(r"\s+", "-", title.strip().lower())
    cleaned = re.sub(r"[^\w-]", "", compact, flags=re.UNICODE)
    return cleaned[:48] or "section"


@dataclass(slots=True)
class RawChunk:
    section: str
    content: str


def split_sliding_window(
    text: str,
    max_chars: int = CHUNK_MAX_CHARS,
    overlap: int = CHUNK_OVERLAP_CHARS,
) -> list[str]:
    clean = text.strip()
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]

    pieces: list[str] = []
    start = 0
    step = max(1, max_chars - overlap)
    while start < len(clean):
        end = min(len(clean), start + max_chars)
        if end < len(clean):
            split_at = max(clean.rfind("\n", start + step // 2, end), clean.rfind(" ", start + step // 2, end))
            if split_at > start:
                end = split_at
        chunk = clean[start:end].strip()
        if chunk:
            pieces.append(chunk)
        if end >= len(clean):
            break
        start = max(start + 1, end - overlap)
    return pieces


def parse_markdown_or_text(raw_text: str) -> list[RawChunk]:
    sections: list[tuple[str, list[str]]] = [("intro", [])]
    for line in raw_text.splitlines():
        match = _HEADING_RE.match(line.strip())
        if match:
            heading_text = match.group(2).strip()
            sections.append((_slugify_section(heading_text), [line]))
        else:
            sections[-1][1].append(line)

    chunks: list[RawChunk] = []
    for sec_name, lines in sections:
        block = "\n".join(lines).strip()
        if not block:
            continue
        for idx, piece in enumerate(split_sliding_window(block), start=1):
            label = sec_name if idx == 1 else f"{sec_name}-{idx}"
            chunks.append(RawChunk(section=label, content=piece))
    return chunks


def parse_pdf_file(pdf_path: Path) -> list[RawChunk]:
    reader = PdfReader(str(pdf_path))
    chunks: list[RawChunk] = []
    for page_idx, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if not text:
            continue
        for sub_idx, piece in enumerate(split_sliding_window(text), start=1):
            label = f"page-{page_idx}" if sub_idx == 1 else f"page-{page_idx}-{sub_idx}"
            chunks.append(RawChunk(section=label, content=piece))
    return chunks


def _extract_file_chunks(file_path: Path) -> list[RawChunk]:
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return parse_pdf_file(file_path)
    return parse_markdown_or_text(file_path.read_text(encoding="utf-8"))


def compute_doc_id(owner_id: str, resolved_path: Path) -> str:
    key = f"{owner_id}:{resolved_path.as_posix().lower()}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _compute_display_source(resolved_path: Path, roots: Sequence[Path]) -> str:
    for root in roots:
        resolved_root = root.resolve()
        if resolved_path == resolved_root or resolved_root in resolved_path.parents:
            return resolved_path.relative_to(resolved_root).as_posix()
    return resolved_path.name


class KnowledgeIngestor:
    """Indexes .md, .txt, and .pdf files into SQLite FTS5 + ChromaDB with Access Policy metadata."""

    def __init__(
        self,
        settings: Settings,
        *,
        chroma_client: Any | None = None,
        embed_fn: EmbedFn | None = None,
    ) -> None:
        self.settings = settings
        self.db_path = settings.data_dir / "ai_agent.db"
        self._chroma = chroma_client or chromadb.PersistentClient(
            path=str(settings.data_dir / "chroma")
        )
        self._embed_fn: EmbedFn = embed_fn or (lambda texts: embed_texts(texts, settings))

    def get_collection(self) -> Any:
        return self._chroma.get_or_create_collection(
            name=COLLECTION_NAME,
            embedding_function=None,
            metadata={"hnsw:space": "cosine"},
        )

    def _allowed_roots_for(self, owner_id: str) -> list[Path]:
        return [
            *self.settings.allowed_ingest_dirs,
            self.settings.sandbox_dir / owner_id,
        ]

    async def ingest_file(
        self,
        file_path: str | Path,
        *,
        owner_id: str = "owner",
        visibility: Visibility = "private",
        allowed_users: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        clean_owner, clean_vis, clean_allowed = normalize_access_policy(
            owner_id, visibility, allowed_users
        )
        roots = self._allowed_roots_for(clean_owner)
        target = resolve_allowed_ingest_path(file_path, roots)
        if not target.is_file():
            raise FileNotFoundError(f"Tệp '{file_path}' không tồn tại.")
        if target.suffix.lower() not in SUPPORTED_INGEST_SUFFIXES:
            allowed_ext = ", ".join(sorted(SUPPORTED_INGEST_SUFFIXES))
            raise ValueError(f"Định dạng '{target.suffix}' không được hỗ trợ (chỉ nhận {allowed_ext}).")

        raw_bytes = await asyncio.to_thread(target.read_bytes)
        allowed_json = json.dumps(clean_allowed, ensure_ascii=False)
        fingerprint = hashlib.sha256(
            raw_bytes + f"|{clean_vis}|{allowed_json}".encode("utf-8")
        ).hexdigest()
        doc_id = compute_doc_id(clean_owner, target)
        display_source = _compute_display_source(target, roots)

        def _check_unchanged() -> int | None:
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT content_hash, chunk_count FROM knowledge_documents WHERE doc_id = ?",
                    (doc_id,),
                ).fetchone()
                if row and row["content_hash"] == fingerprint:
                    return int(row["chunk_count"])
                return None

        existing_chunks = await run_db(_check_unchanged)
        if existing_chunks is not None:
            return {
                "doc_id": doc_id,
                "source": display_source,
                "chunks": existing_chunks,
                "skipped": True,
            }

        parsed_chunks = await asyncio.to_thread(_extract_file_chunks, target)
        if not parsed_chunks:
            await self.remove_document_by_path(clean_owner, target)
            return {"doc_id": doc_id, "source": display_source, "chunks": 0, "skipped": False}

        vectors = await self._embed_fn([c.content for c in parsed_chunks])
        if len(vectors) != len(parsed_chunks):
            raise RuntimeError("Embedding count mismatch during knowledge ingestion.")

        now = _utc_now_iso()
        chunk_ids = [f"{doc_id}:{idx}" for idx in range(len(parsed_chunks))]
        metadatas = [
            {
                "doc_id": doc_id,
                "source": display_source,
                "section": c.section,
                "owner_id": clean_owner,
                "visibility": clean_vis,
            }
            for c in parsed_chunks
        ]

        def _persist_both() -> None:
            collection = self.get_collection()
            collection.delete(where={"doc_id": doc_id})
            collection.upsert(
                ids=chunk_ids,
                embeddings=vectors,
                documents=[c.content for c in parsed_chunks],
                metadatas=metadatas,
            )
            with connect_db(self.db_path) as conn:
                conn.execute("DELETE FROM knowledge_chunks WHERE doc_id = ?", (doc_id,))
                conn.execute(
                    """
                    INSERT INTO knowledge_documents (
                        doc_id, source_path, display_source, owner_id, visibility,
                        allowed_users_json, content_hash, chunk_count, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(doc_id) DO UPDATE SET
                        display_source = excluded.display_source,
                        visibility = excluded.visibility,
                        allowed_users_json = excluded.allowed_users_json,
                        content_hash = excluded.content_hash,
                        chunk_count = excluded.chunk_count,
                        ingested_at = excluded.ingested_at
                    """,
                    (
                        doc_id,
                        target.as_posix(),
                        display_source,
                        clean_owner,
                        clean_vis,
                        allowed_json,
                        fingerprint,
                        len(parsed_chunks),
                        now,
                    ),
                )
                conn.executemany(
                    "INSERT INTO knowledge_chunks (chunk_id, doc_id, section, content) "
                    "VALUES (?, ?, ?, ?)",
                    [
                        (cid, doc_id, c.section, c.content)
                        for cid, c in zip(chunk_ids, parsed_chunks, strict=True)
                    ],
                )
                conn.commit()

        await run_db(_persist_both)
        return {
            "doc_id": doc_id,
            "source": display_source,
            "chunks": len(parsed_chunks),
            "skipped": False,
        }

    async def ingest_path(
        self,
        raw_path: str | Path,
        *,
        owner_id: str = "owner",
        visibility: Visibility = "private",
        allowed_users: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        clean_owner, clean_vis, clean_allowed = normalize_access_policy(
            owner_id, visibility, allowed_users
        )
        roots = self._allowed_roots_for(clean_owner)
        target = resolve_allowed_ingest_path(raw_path, roots)
        if not target.exists():
            raise FileNotFoundError(f"Đường dẫn '{raw_path}' không tồn tại.")

        if target.is_file():
            single = await self.ingest_file(
                target,
                owner_id=clean_owner,
                visibility=clean_vis,
                allowed_users=clean_allowed,
            )
            return {"documents": [single], "total_chunks": single["chunks"]}

        def _collect_files() -> list[Path]:
            found: list[Path] = []
            for item in sorted(target.rglob("*")):
                if (
                    item.is_file()
                    and item.suffix.lower() in SUPPORTED_INGEST_SUFFIXES
                    and not is_sensitive_path(item, target)
                ):
                    found.append(item)
            return found

        files = await asyncio.to_thread(_collect_files)
        results: list[dict[str, Any]] = []
        for fpath in files:
            res = await self.ingest_file(
                fpath,
                owner_id=clean_owner,
                visibility=clean_vis,
                allowed_users=clean_allowed,
            )
            results.append(res)
        return {
            "documents": results,
            "total_chunks": sum(int(r["chunks"]) for r in results),
        }

    async def remove_document_by_path(self, owner_id: str, file_path: str | Path) -> bool:
        target = Path(file_path).resolve()
        doc_id = compute_doc_id(owner_id, target)

        def _delete_both() -> bool:
            collection = self.get_collection()
            collection.delete(where={"doc_id": doc_id})
            with connect_db(self.db_path) as conn:
                conn.execute("DELETE FROM knowledge_chunks WHERE doc_id = ?", (doc_id,))
                cur = conn.execute("DELETE FROM knowledge_documents WHERE doc_id = ?", (doc_id,))
                conn.commit()
                return cur.rowcount > 0

        return await run_db(_delete_both)

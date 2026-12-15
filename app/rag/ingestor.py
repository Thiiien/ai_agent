from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import chromadb
import httpx
from pypdf import PdfReader

from app.core.config import Settings
from app.core.llm_client import embed_texts
from app.memory.db import connect_db, run_db
from app.security.access_policy import Visibility, normalize_access_policy
from app.tools.sandbox import is_sensitive_path, resolve_allowed_ingest_path

SUPPORTED_INGEST_SUFFIXES = frozenset({".md", ".txt", ".pdf", ".json", ".csv"})
CHUNK_MAX_CHARS = 700
CHUNK_OVERLAP_CHARS = 100
DEFAULT_CHILD_MAX_CHARS = 450
DEFAULT_PARENT_MAX_CHARS = 1600
COLLECTION_NAME = "knowledge_base"
SYNC_BATCH_SIZE = 32
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+)$")
_MD_TABLE_SEP_RE = re.compile(r"^\|\s*:?-{2,}:?(?:\s*\|\s*:?-{2,}:?)+\s*\|?$")

EmbedFn = Callable[[list[str]], Awaitable[list[list[float]]]]


def _normalize_embedding_model_id(raw_model_id: str) -> str:
    clean = (raw_model_id or "").strip().lower()
    if clean.endswith(":latest"):
        clean = clean[: -len(":latest")].strip()
    return clean or "bge-m3"


def resolve_collection_name(embedding_model_id: str) -> str:
    norm = _normalize_embedding_model_id(embedding_model_id)
    if norm == "bge-m3":
        return COLLECTION_NAME
    slug = re.sub(r"[^a-z0-9]+", "_", norm).strip("_") or "custom"
    max_slug = 63 - len(f"{COLLECTION_NAME}__")
    if len(slug) > max_slug:
        digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:8]
        head = slug[: max_slug - 9].rstrip("_") or "m"
        slug = f"{head}_{digest}"
    return f"{COLLECTION_NAME}__{slug}"


def _is_dimension_mismatch_error(exc: BaseException) -> bool:
    if exc.__class__.__name__ == "InvalidDimensionException":
        return True
    return "dimension" in str(exc).lower()


def _is_embedding_connection_error(exc: BaseException) -> bool:
    return isinstance(
        exc,
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.PoolTimeout,
            httpx.NetworkError,
            ConnectionError,
            TimeoutError,
            OSError,
        ),
    )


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
    parent_id: str = ""
    parent_content: str = ""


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


def _is_md_table_row(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.count("|") >= 2


def _is_md_table_sep(line: str) -> bool:
    return bool(_MD_TABLE_SEP_RE.match(line.strip()))


def _split_lines_with_headers(
    lines: Sequence[str],
    *,
    max_chars: int,
    heading_prefix: str = "",
) -> list[str]:
    """Split section lines into <= max_chars blocks while repeating heading breadcrumbs & table headers."""
    clean_heading = heading_prefix.strip()
    windows: list[str] = []
    cur_lines: list[str] = [clean_heading] if clean_heading else []
    cur_has_body = False
    active_table_hdr = ""

    def _cur_len() -> int:
        return sum(len(x) for x in cur_lines) + max(0, len(cur_lines) - 1)

    def _flush() -> None:
        nonlocal cur_lines, cur_has_body
        if cur_has_body:
            txt = "\n".join(cur_lines).strip()
            if txt:
                windows.append(txt)
        cur_lines = [clean_heading] if clean_heading else []
        if active_table_hdr:
            cur_lines.append(active_table_hdr)
        cur_has_body = False

    idx = 0
    total = len(lines)
    while idx < total:
        raw_ln = lines[idx]
        stripped = raw_ln.strip()

        # Detect start of a Markdown pipe table (header row + separator row)
        if (
            idx + 1 < total
            and _is_md_table_row(stripped)
            and _is_md_table_sep(lines[idx + 1])
        ):
            tbl_hdr = f"{stripped}\n{lines[idx + 1].strip()}"
            if cur_has_body and (_cur_len() + 1 + len(tbl_hdr) > max_chars):
                active_table_hdr = ""
                _flush()
            active_table_hdr = tbl_hdr
            cur_lines.append(tbl_hdr)
            cur_has_body = True
            idx += 2
            continue

        if active_table_hdr and not _is_md_table_row(stripped):
            active_table_hdr = ""

        prefix_overhead = (len(clean_heading) + 1 if clean_heading else 0) + (
            len(active_table_hdr) + 1 if active_table_hdr else 0
        )
        avail = max(120, max_chars - prefix_overhead)

        if len(raw_ln) > avail and not active_table_hdr:
            if cur_has_body:
                _flush()
            overlap = min(CHUNK_OVERLAP_CHARS, max(20, avail // 5))
            for piece in split_sliding_window(raw_ln, max_chars=avail, overlap=overlap):
                block = f"{clean_heading}\n{piece}".strip() if clean_heading else piece
                if block:
                    windows.append(block)
            idx += 1
            continue

        projected = _cur_len() + (1 if cur_lines else 0) + len(raw_ln)
        if cur_has_body and projected > max_chars:
            _flush()

        cur_lines.append(raw_ln)
        if stripped:
            cur_has_body = True
        idx += 1

    if cur_has_body:
        txt = "\n".join(cur_lines).strip()
        if txt:
            windows.append(txt)
    elif clean_heading and not windows:
        windows.append(clean_heading)
    return windows


def _parse_csv_parent_child(
    raw_text: str,
    *,
    child_max_chars: int,
    parent_max_chars: int,
) -> list[RawChunk]:
    non_empty = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    if not non_empty:
        return []
    if len(non_empty) == 1:
        only = non_empty[0]
        return [RawChunk(section="intro", content=only, parent_id="intro:p1", parent_content=only)]

    csv_header = non_empty[0]
    data_rows = non_empty[1:]
    parent_blocks = _split_lines_with_headers(
        data_rows,
        max_chars=parent_max_chars,
        heading_prefix=csv_header,
    )
    chunks: list[RawChunk] = []
    c_counter = 0
    for p_idx, p_text in enumerate(parent_blocks, start=1):
        pid = f"csv:p{p_idx}"
        p_rows = p_text.splitlines()[1:] if p_text.startswith(csv_header) else p_text.splitlines()
        child_blocks = (
            [p_text]
            if len(p_text) <= child_max_chars
            else _split_lines_with_headers(
                p_rows,
                max_chars=child_max_chars,
                heading_prefix=csv_header,
            )
        )
        for c_text in child_blocks:
            c_counter += 1
            label = "csv" if c_counter == 1 else f"csv-{c_counter}"
            chunks.append(
                RawChunk(
                    section=label,
                    content=c_text,
                    parent_id=pid,
                    parent_content=p_text,
                )
            )
    return chunks


def parse_markdown_or_text(
    raw_text: str,
    *,
    child_max_chars: int = DEFAULT_CHILD_MAX_CHARS,
    parent_max_chars: int = DEFAULT_PARENT_MAX_CHARS,
    is_csv: bool = False,
) -> list[RawChunk]:
    if is_csv:
        return _parse_csv_parent_child(
            raw_text,
            child_max_chars=child_max_chars,
            parent_max_chars=parent_max_chars,
        )

    # Build hierarchical sections with H1 > H2 > H3 breadcrumb headers
    heading_stack: dict[int, str] = {}
    sections: list[tuple[str, str, list[str]]] = [("intro", "", [])]
    for line in raw_text.splitlines():
        match = _HEADING_RE.match(line.strip())
        if match:
            lvl = len(match.group(1))
            heading_text = match.group(2).strip()
            for deeper in [k for k in heading_stack if k >= lvl]:
                del heading_stack[deeper]
            heading_stack[lvl] = heading_text
            chain = " > ".join(heading_stack[k] for k in sorted(heading_stack))
            breadcrumb = f"{'#' * lvl} {chain}"
            sections.append((_slugify_section(heading_text), breadcrumb, []))
        else:
            sections[-1][2].append(line)

    chunks: list[RawChunk] = []
    eff_parent = max(parent_max_chars, child_max_chars)
    for sec_idx, (sec_name, breadcrumb, body_lines) in enumerate(sections):
        body_joined = "\n".join(body_lines).strip()
        if not body_joined:
            if not breadcrumb:
                continue
            # Skip empty container heading (e.g. '# H1' immediately followed by '## H1 > H2')
            raw_hdr_chain = breadcrumb.lstrip("#").strip()
            if sec_idx + 1 < len(sections) and raw_hdr_chain in sections[sec_idx + 1][1]:
                continue

        parent_blocks = _split_lines_with_headers(
            body_lines,
            max_chars=eff_parent,
            heading_prefix=breadcrumb,
        )
        sub_counter = 0
        for p_idx, p_text in enumerate(parent_blocks, start=1):
            pid = f"{sec_name}:p{p_idx}"
            if len(p_text) <= child_max_chars:
                child_blocks = [p_text]
            else:
                p_lines = p_text.splitlines()
                if breadcrumb and p_lines and p_lines[0].strip() == breadcrumb:
                    p_lines = p_lines[1:]
                child_blocks = _split_lines_with_headers(
                    p_lines,
                    max_chars=child_max_chars,
                    heading_prefix=breadcrumb,
                )
            for c_text in child_blocks:
                sub_counter += 1
                label = sec_name if sub_counter == 1 else f"{sec_name}-{sub_counter}"
                chunks.append(
                    RawChunk(
                        section=label,
                        content=c_text,
                        parent_id=pid,
                        parent_content=p_text,
                    )
                )
    return chunks


def parse_pdf_file(
    pdf_path: Path,
    *,
    child_max_chars: int = DEFAULT_CHILD_MAX_CHARS,
    parent_max_chars: int = DEFAULT_PARENT_MAX_CHARS,
) -> list[RawChunk]:
    reader = PdfReader(str(pdf_path))
    chunks: list[RawChunk] = []
    eff_parent = max(parent_max_chars, child_max_chars)
    for page_idx, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if not text:
            continue
        page_hdr = f"# Page {page_idx}"
        parent_blocks = _split_lines_with_headers(
            text.splitlines(),
            max_chars=eff_parent,
            heading_prefix=page_hdr,
        )
        sub_counter = 0
        for p_idx, p_text in enumerate(parent_blocks, start=1):
            pid = f"page-{page_idx}:p{p_idx}"
            if len(p_text) <= child_max_chars:
                child_blocks = [p_text]
            else:
                p_lines = p_text.splitlines()
                if p_lines and p_lines[0].strip() == page_hdr:
                    p_lines = p_lines[1:]
                child_blocks = _split_lines_with_headers(
                    p_lines,
                    max_chars=child_max_chars,
                    heading_prefix=page_hdr,
                )
            for c_text in child_blocks:
                sub_counter += 1
                label = f"page-{page_idx}" if sub_counter == 1 else f"page-{page_idx}-{sub_counter}"
                chunks.append(
                    RawChunk(
                        section=label,
                        content=c_text,
                        parent_id=pid,
                        parent_content=p_text,
                    )
                )
    return chunks


def _extract_file_chunks(
    file_path: Path,
    *,
    child_max_chars: int = DEFAULT_CHILD_MAX_CHARS,
    parent_max_chars: int = DEFAULT_PARENT_MAX_CHARS,
) -> list[RawChunk]:
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return parse_pdf_file(
            file_path,
            child_max_chars=child_max_chars,
            parent_max_chars=parent_max_chars,
        )
    return parse_markdown_or_text(
        file_path.read_text(encoding="utf-8"),
        child_max_chars=child_max_chars,
        parent_max_chars=parent_max_chars,
        is_csv=(suffix == ".csv"),
    )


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
        self._raw_embed_fn: EmbedFn = embed_fn or (lambda texts: embed_texts(texts, settings))
        self._embed_fn: EmbedFn = self._embed_with_circuit_breaker
        self._circuit_open_until: float = 0.0
        self._circuit_last_error: str | None = None
        self.vector_sync_in_progress: bool = False
        self._sync_lock = asyncio.Lock()
        self._inflight_doc_ids: set[str] = set()

    @property
    def is_embedding_circuit_open(self) -> bool:
        return time.monotonic() < self._circuit_open_until

    def _trip_embedding_circuit(self, exc: BaseException) -> None:
        self._circuit_open_until = (
            time.monotonic() + self.settings.embedding_circuit_cooldown_seconds
        )
        self._circuit_last_error = str(exc)

    def _close_embedding_circuit(self) -> None:
        self._circuit_open_until = 0.0
        self._circuit_last_error = None

    async def _embed_with_circuit_breaker(self, texts: list[str]) -> list[list[float]]:
        try:
            vectors = await self._raw_embed_fn(texts)
        except BaseException as exc:
            if _is_embedding_connection_error(exc):
                self._trip_embedding_circuit(exc)
            raise
        self._close_embedding_circuit()
        return vectors

    async def embed_query_vectors(self, queries: list[str]) -> list[list[float]]:
        if not queries or self.is_embedding_circuit_open:
            return []
        return await self._embed_with_circuit_breaker(queries)

    def get_vector_sync_status(self) -> dict[str, Any]:
        now = time.monotonic()
        is_open = now < self._circuit_open_until
        rem = max(0.0, self._circuit_open_until - now) if is_open else 0.0
        return {
            "vector_collection": self.collection_name,
            "vector_sync_in_progress": self.vector_sync_in_progress,
            "embedding_circuit_open": is_open,
            "embedding_circuit_state": "open" if is_open else "closed",
            "embedding_circuit_remaining_seconds": round(rem, 2),
            "embedding_circuit_last_error": self._circuit_last_error if is_open else None,
            "retrieval_mode": "fts5_only" if is_open else "hybrid_vector_fts5",
        }

    @property
    def collection_name(self) -> str:
        return resolve_collection_name(self.settings.local_embedding_model_id)

    def get_collection(self) -> Any:
        return self._chroma.get_or_create_collection(
            name=self.collection_name,
            embedding_function=None,
            metadata={"hnsw:space": "cosine"},
        )

    def _content_fingerprint(self, raw_bytes: bytes, visibility: str, allowed_json: str) -> str:
        chunk_cfg = f"pc2:{self.settings.rag_child_max_chars}:{self.settings.rag_parent_max_chars}"
        return hashlib.sha256(
            raw_bytes + f"|{visibility}|{allowed_json}|{chunk_cfg}".encode("utf-8")
        ).hexdigest()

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
        force: bool = False,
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
        fingerprint = self._content_fingerprint(raw_bytes, clean_vis, allowed_json)
        doc_id = compute_doc_id(clean_owner, target)
        display_source = _compute_display_source(target, roots)
        self._inflight_doc_ids.add(doc_id)
        try:
            return await self._ingest_resolved_file(
                target=target,
                doc_id=doc_id,
                display_source=display_source,
                clean_owner=clean_owner,
                clean_vis=clean_vis,
                clean_allowed=clean_allowed,
                raw_bytes=raw_bytes,
                allowed_json=allowed_json,
                fingerprint=fingerprint,
                force=force,
            )
        finally:
            self._inflight_doc_ids.discard(doc_id)

    async def _ingest_resolved_file(
        self,
        *,
        target: Path,
        doc_id: str,
        display_source: str,
        clean_owner: str,
        clean_vis: Visibility,
        clean_allowed: list[str],
        raw_bytes: bytes,
        allowed_json: str,
        fingerprint: str,
        force: bool,
    ) -> dict[str, Any]:
        _ = (clean_allowed, raw_bytes)

        if not force:
            def _check_unchanged() -> int | None:
                with connect_db(self.db_path) as conn:
                    row = conn.execute(
                        "SELECT content_hash, chunk_count FROM knowledge_documents WHERE doc_id = ?",
                        (doc_id,),
                    ).fetchone()
                    if not row or row["content_hash"] != fingerprint:
                        return None
                    expected = int(row["chunk_count"])
                if expected > 0:
                    try:
                        existing_ids = (
                            self.get_collection()
                            .get(where={"doc_id": doc_id}, include=[])
                            .get("ids")
                            or []
                        )
                        if len(existing_ids) != expected:
                            return None
                    except Exception:  # noqa: BLE001
                        return None
                return expected

            existing_chunks = await run_db(_check_unchanged)
            if existing_chunks is not None:
                return {
                    "doc_id": doc_id,
                    "source": display_source,
                    "chunks": existing_chunks,
                    "skipped": True,
                }

        parsed_chunks = await asyncio.to_thread(
            _extract_file_chunks,
            target,
            child_max_chars=self.settings.rag_child_max_chars,
            parent_max_chars=self.settings.rag_parent_max_chars,
        )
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
                    "INSERT INTO knowledge_chunks "
                    "(chunk_id, doc_id, section, content, parent_id, parent_content) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (
                            cid,
                            doc_id,
                            c.section,
                            c.content,
                            c.parent_id,
                            c.parent_content or c.content,
                        )
                        for cid, c in zip(chunk_ids, parsed_chunks, strict=True)
                    ],
                )
                conn.commit()
            collection = self.get_collection()
            collection.delete(where={"doc_id": doc_id})
            collection.upsert(
                ids=chunk_ids,
                embeddings=vectors,
                documents=[c.content for c in parsed_chunks],
                metadatas=metadatas,
            )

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

    def is_sandbox_source(self, source_path: str) -> bool:
        norm = source_path.replace("\\", "/").lower()
        if "/workspace_sandbox/" in norm:
            return True
        try:
            resolved_src = Path(source_path).resolve()
            resolved_sandbox = self.settings.sandbox_dir.resolve()
            return resolved_src == resolved_sandbox or resolved_sandbox in resolved_src.parents
        except OSError:
            return False

    def resolve_portable_source_path(
        self,
        stored_path: str,
        owner_id: str,
        display_source: str = "",
    ) -> Path | None:
        """Resolve stored document paths across bare-metal drive/OS moves (e.g. C:/.../data -> /opt/ai_agent/data)."""
        roots = self._allowed_roots_for(owner_id)
        candidates: list[Path] = [Path(stored_path)]

        norm = stored_path.replace("\\", "/")
        low_norm = norm.lower()
        if "/workspace_sandbox/" in low_norm:
            idx = low_norm.rfind("/workspace_sandbox/") + len("/workspace_sandbox/")
            tail = norm[idx:].lstrip("/")
            if tail:
                candidates.append(self.settings.sandbox_dir / tail)
        if "/knowledge_uploads/" in low_norm:
            idx = low_norm.rfind("/knowledge_uploads/") + len("/knowledge_uploads/")
            tail = norm[idx:].lstrip("/")
            if tail:
                candidates.append(self.settings.data_dir / "knowledge_uploads" / tail)
                for root_dir in self.settings.allowed_ingest_dirs:
                    candidates.append(root_dir / tail)

        clean_disp = display_source.replace("\\", "/").lstrip("/")
        if clean_disp:
            candidates.append(self.settings.data_dir / "knowledge_uploads" / clean_disp)
            candidates.append(self.settings.sandbox_dir / owner_id / clean_disp)
            for root_dir in self.settings.allowed_ingest_dirs:
                candidates.append(root_dir / clean_disp)

        for cand in candidates:
            try:
                resolved = resolve_allowed_ingest_path(cand, roots)
                if resolved.is_file():
                    return resolved
            except (PermissionError, OSError, ValueError):
                continue
        return None

    async def list_all_documents(self) -> list[dict[str, Any]]:
        def _query() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    "SELECT doc_id, source_path, display_source, owner_id, visibility, "
                    "allowed_users_json, chunk_count, ingested_at "
                    "FROM knowledge_documents ORDER BY ingested_at DESC"
                ).fetchall()
            items: list[dict[str, Any]] = []
            for r in rows:
                raw_allowed = json.loads(r["allowed_users_json"] or "[]")
                src_path = str(r["source_path"])
                items.append(
                    {
                        "doc_id": str(r["doc_id"]),
                        "source_path": src_path,
                        "display_source": str(r["display_source"]),
                        "owner_id": str(r["owner_id"]),
                        "visibility": str(r["visibility"]),
                        "allowed_users": raw_allowed if isinstance(raw_allowed, list) else [],
                        "chunk_count": int(r["chunk_count"]),
                        "ingested_at": str(r["ingested_at"]),
                        "is_sandbox_note": self.is_sandbox_source(src_path),
                    }
                )
            return items

        return await run_db(_query)

    async def update_document_policy(
        self,
        doc_id: str,
        *,
        visibility: Visibility,
        allowed_users: Sequence[str] | None = None,
    ) -> dict[str, Any] | None:
        def _update() -> dict[str, Any] | None:
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT * FROM knowledge_documents WHERE doc_id = ?",
                    (doc_id,),
                ).fetchone()
                if row is None:
                    return None
                src_path = str(row["source_path"])
                if self.is_sandbox_source(src_path):
                    raise ValueError(
                        "Sandbox Note đồng bộ từ thư mục cá nhân luôn cố định mức 'private'."
                    )
                owner_id = str(row["owner_id"])
                _, clean_vis, clean_allowed = normalize_access_policy(
                    owner_id, visibility, allowed_users
                )
                allowed_json = json.dumps(clean_allowed, ensure_ascii=False)
                new_hash = str(row["content_hash"])
                src_file = self.resolve_portable_source_path(
                    src_path,
                    owner_id,
                    str(row["display_source"]),
                )
                if src_file is not None and src_file.is_file():
                    new_hash = self._content_fingerprint(
                        src_file.read_bytes(),
                        clean_vis,
                        allowed_json,
                    )

                collection = self.get_collection()
                existing = collection.get(where={"doc_id": doc_id}, include=["metadatas"])
                ids = existing.get("ids") or []
                metas = existing.get("metadatas") or []
                if ids and metas:
                    updated_metas = [{**dict(m), "visibility": clean_vis} for m in metas]
                    collection.update(ids=ids, metadatas=updated_metas)

                conn.execute(
                    "UPDATE knowledge_documents SET visibility = ?, allowed_users_json = ?, "
                    "content_hash = ? WHERE doc_id = ?",
                    (clean_vis, allowed_json, new_hash, doc_id),
                )
                conn.commit()
                return {
                    "doc_id": doc_id,
                    "display_source": str(row["display_source"]),
                    "owner_id": owner_id,
                    "visibility": clean_vis,
                    "allowed_users": clean_allowed,
                    "chunk_count": int(row["chunk_count"]),
                    "ingested_at": str(row["ingested_at"]),
                    "is_sandbox_note": False,
                }

        return await run_db(_update)

    async def delete_document_by_id(self, doc_id: str) -> bool:
        uploads_root = (self.settings.data_dir / "knowledge_uploads").resolve()

        def _delete() -> bool:
            with connect_db(self.db_path) as conn:
                row = conn.execute(
                    "SELECT source_path, owner_id, display_source FROM knowledge_documents WHERE doc_id = ?",
                    (doc_id,),
                ).fetchone()
                if row is None:
                    return False
                src_path = str(row["source_path"])
                owner_id = str(row["owner_id"])
                disp_src = str(row["display_source"])
                collection = self.get_collection()
                collection.delete(where={"doc_id": doc_id})
                conn.execute("DELETE FROM knowledge_chunks WHERE doc_id = ?", (doc_id,))
                conn.execute("DELETE FROM knowledge_documents WHERE doc_id = ?", (doc_id,))
                other_refs = conn.execute(
                    "SELECT 1 FROM knowledge_documents WHERE source_path = ? LIMIT 1",
                    (src_path,),
                ).fetchone()
                conn.commit()

            if other_refs is None:
                try:
                    resolved = self.resolve_portable_source_path(src_path, owner_id, disp_src)
                    if (
                        resolved is not None
                        and resolved != uploads_root
                        and uploads_root in resolved.parents
                        and resolved.is_file()
                    ):
                        resolved.unlink()
                except OSError:
                    pass
            return True

        return await run_db(_delete)

    async def reindex_all_documents(self) -> dict[str, Any]:
        """Re-chunk and re-embed every indexed Knowledge Document using current Parent-Child settings."""
        from app.memory.db import init_db

        await run_db(init_db, self.db_path)

        def _load_registered() -> list[dict[str, Any]]:
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    "SELECT doc_id, source_path, display_source, owner_id, visibility, allowed_users_json "
                    "FROM knowledge_documents ORDER BY ingested_at ASC"
                ).fetchall()
            return [dict(r) for r in rows]

        registered = await run_db(_load_registered)
        reindexed_docs: list[dict[str, Any]] = []
        removed_missing: list[str] = []
        migrated_paths = 0
        total_chunks = 0

        for item in registered:
            old_doc_id = str(item["doc_id"])
            owner_id = str(item["owner_id"])
            disp_src = str(item["display_source"])
            vis: Visibility = item["visibility"]
            raw_allowed = json.loads(str(item["allowed_users_json"] or "[]"))
            allowed_list = raw_allowed if isinstance(raw_allowed, list) else []
            resolved_src = self.resolve_portable_source_path(
                str(item["source_path"]),
                owner_id,
                disp_src,
            )
            if resolved_src is None:
                await self.delete_document_by_id(old_doc_id)
                removed_missing.append(disp_src)
                continue

            new_doc_id = compute_doc_id(owner_id, resolved_src)
            if new_doc_id != old_doc_id:
                migrated_paths += 1

                def _purge_old_id(stale_id: str = old_doc_id) -> None:
                    self.get_collection().delete(where={"doc_id": stale_id})
                    with connect_db(self.db_path) as conn:
                        conn.execute("DELETE FROM knowledge_chunks WHERE doc_id = ?", (stale_id,))
                        conn.execute("DELETE FROM knowledge_documents WHERE doc_id = ?", (stale_id,))
                        conn.commit()

                await run_db(_purge_old_id)

            res = await self.ingest_file(
                resolved_src,
                owner_id=owner_id,
                visibility=vis,
                allowed_users=allowed_list,
                force=True,
            )
            reindexed_docs.append(res)
            total_chunks += int(res["chunks"])

        return {
            "reindexed_count": len(reindexed_docs),
            "migrated_paths": migrated_paths,
            "total_chunks": total_chunks,
            "removed_missing": removed_missing,
            "child_max_chars": self.settings.rag_child_max_chars,
            "parent_max_chars": self.settings.rag_parent_max_chars,
        }

    async def sync_missing_vectors(self) -> dict[str, int]:
        """Backfill missing SQLite chunks into the active Chroma collection and prune orphaned IDs."""
        async with self._sync_lock:
            self.vector_sync_in_progress = True
            try:
                return await self._sync_missing_vectors_locked()
            finally:
                self.vector_sync_in_progress = False

    async def _sync_missing_vectors_locked(self) -> dict[str, int]:
        inflight_snapshot = set(self._inflight_doc_ids)

        def _inspect_state() -> tuple[list[dict[str, str]], dict[str, tuple[str, dict[str, Any]]]]:
            # Read Chroma BEFORE SQLite while writers commit SQLite BEFORE Chroma so in-flight
            # upserts are never misclassified as orphaned vectors.
            collection = self.get_collection()
            existing = collection.get(include=["documents", "metadatas"])
            ex_ids = existing.get("ids") or []
            ex_docs = existing.get("documents") or []
            ex_metas = existing.get("metadatas") or []
            chroma_map: dict[str, tuple[str, dict[str, Any]]] = {}
            for idx, raw_cid in enumerate(ex_ids):
                doc_txt = str(ex_docs[idx] or "") if idx < len(ex_docs) else ""
                raw_meta = ex_metas[idx] if idx < len(ex_metas) else None
                meta_dict = dict(raw_meta) if isinstance(raw_meta, dict) else {}
                chroma_map[str(raw_cid)] = (doc_txt, meta_dict)

            if not self.db_path.is_file():
                rows_out: list[dict[str, str]] = []
            else:
                from app.memory.db import init_db

                init_db(self.db_path)
                with connect_db(self.db_path) as conn:
                    db_rows = conn.execute(
                        """
                        SELECT c.chunk_id, c.doc_id, c.section, c.content,
                               d.display_source, d.owner_id, d.visibility
                        FROM knowledge_chunks AS c
                        JOIN knowledge_documents AS d ON d.doc_id = c.doc_id
                        ORDER BY c.id ASC
                        """
                    ).fetchall()
                rows_out = [
                    {
                        "chunk_id": str(r["chunk_id"]),
                        "doc_id": str(r["doc_id"]),
                        "section": str(r["section"]),
                        "content": str(r["content"]),
                        "source": str(r["display_source"]),
                        "owner_id": str(r["owner_id"]),
                        "visibility": str(r["visibility"]),
                    }
                    for r in db_rows
                ]
            return rows_out, chroma_map

        rows, chroma_map = await run_db(_inspect_state)
        active_inflight = inflight_snapshot | self._inflight_doc_ids
        sqlite_ids = {r["chunk_id"] for r in rows}
        orphan_ids = sorted(
            cid
            for cid in (set(chroma_map.keys()) - sqlite_ids)
            if cid.split(":", 1)[0] not in active_inflight
        )
        if orphan_ids:
            def _delete_orphans() -> None:
                col = self.get_collection()
                for start in range(0, len(orphan_ids), 500):
                    col.delete(ids=orphan_ids[start : start + 500])

            await run_db(_delete_orphans)

        missing: list[dict[str, str]] = []
        drifted_updates: list[tuple[str, dict[str, Any]]] = []
        for r in rows:
            if r["doc_id"] in active_inflight:
                continue
            cid = r["chunk_id"]
            existing_entry = chroma_map.get(cid)
            if existing_entry is None or (existing_entry[0] and existing_entry[0] != r["content"]):
                missing.append(r)
                continue
            stored_meta = existing_entry[1]
            if (
                stored_meta.get("visibility") != r["visibility"]
                or stored_meta.get("owner_id") != r["owner_id"]
                or stored_meta.get("section") != r["section"]
            ):
                drifted_updates.append(
                    (
                        cid,
                        {
                            **stored_meta,
                            "doc_id": r["doc_id"],
                            "source": r["source"],
                            "section": r["section"],
                            "owner_id": r["owner_id"],
                            "visibility": r["visibility"],
                        },
                    )
                )

        if drifted_updates:
            def _update_drifted_metadatas() -> None:
                col = self.get_collection()
                for start in range(0, len(drifted_updates), 500):
                    batch_slice = drifted_updates[start : start + 500]
                    col.update(
                        ids=[item[0] for item in batch_slice],
                        metadatas=[item[1] for item in batch_slice],
                    )

            await run_db(_update_drifted_metadatas)

        async def _sync_rows(
            target_rows: list[dict[str, str]],
            *,
            allow_recreate: bool,
        ) -> tuple[int, bool]:
            synced = 0
            for start in range(0, len(target_rows), SYNC_BATCH_SIZE):
                batch = target_rows[start : start + SYNC_BATCH_SIZE]
                vectors = await self._embed_fn([item["content"] for item in batch])
                if len(vectors) != len(batch):
                    raise RuntimeError("Embedding count mismatch during vector sync.")
                ids = [item["chunk_id"] for item in batch]
                docs = [item["content"] for item in batch]
                metas = [
                    {
                        "doc_id": item["doc_id"],
                        "source": item["source"],
                        "section": item["section"],
                        "owner_id": item["owner_id"],
                        "visibility": item["visibility"],
                    }
                    for item in batch
                ]
                try:
                    await run_db(
                        lambda ids=ids, vectors=vectors, docs=docs, metas=metas: (
                            self.get_collection().upsert(
                                ids=ids,
                                embeddings=vectors,
                                documents=docs,
                                metadatas=metas,
                            )
                        )
                    )
                except Exception as exc:
                    if (
                        allow_recreate
                        and self.collection_name != COLLECTION_NAME
                        and _is_dimension_mismatch_error(exc)
                    ):
                        await run_db(
                            lambda: self._chroma.delete_collection(name=self.collection_name)
                        )
                        return 0, True
                    raise
                synced += len(batch)
            return synced, False

        synced_chunks = 0
        if missing:
            synced_chunks, recreated = await _sync_rows(missing, allow_recreate=True)
            if recreated:
                synced_chunks, _ = await _sync_rows(rows, allow_recreate=False)

        chroma_total = await run_db(lambda: int(self.get_collection().count()))
        return {
            "sqlite_chunks": len(rows),
            "chroma_vectors": chroma_total,
            "synced_chunks": synced_chunks,
            "deleted_orphans": len(orphan_ids),
            "updated_metadatas": len(drifted_updates),
        }

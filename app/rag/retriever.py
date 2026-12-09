from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import httpx
from agent_framework import tool
from pydantic import Field

from app.api.schemas import CitationDTO
from app.memory.db import connect_db, run_db
from app.memory.memory_store import build_safe_fts_query
from app.rag.ingestor import SUPPORTED_INGEST_SUFFIXES, KnowledgeIngestor
from app.security.access_policy import Principal, list_authorized_doc_ids
from app.tools.notes_files import NoteChangedHook, truncate_tool_output

logger = logging.getLogger(__name__)

MAX_COSINE_DISTANCE = 0.80
RRF_K = 60


@dataclass(slots=True)
class SearchHit:
    chunk_id: str
    doc_id: str
    source: str
    section: str
    content: str
    score: float

    @property
    def citation_id(self) -> str:
        return f"{self.source}#{self.section}"


class KnowledgeRetriever:
    """Hybrid Multilingual Vector (ChromaDB) + Keyword (SQLite FTS5) retriever with Pre-LLM ACL."""

    def __init__(self, ingestor: KnowledgeIngestor) -> None:
        self.ingestor = ingestor
        self.db_path = ingestor.db_path

    async def search(
        self,
        query: str,
        user: Principal,
        top_k: int = 4,
    ) -> list[SearchHit]:
        clean_query = query.strip()
        if not clean_query:
            return []
        safe_k = max(1, min(top_k, 20))

        def _load_allowed_sources() -> dict[str, str]:
            with connect_db(self.db_path) as conn:
                allowed_ids = list_authorized_doc_ids(conn, user)
                if not allowed_ids:
                    return {}
                placeholders = ",".join("?" for _ in allowed_ids)
                rows = conn.execute(
                    f"SELECT doc_id, display_source FROM knowledge_documents "  # noqa: S608
                    f"WHERE doc_id IN ({placeholders})",
                    tuple(allowed_ids),
                ).fetchall()
                return {str(r["doc_id"]): str(r["display_source"]) for r in rows}

        allowed_map = await run_db(_load_allowed_sources)
        if not allowed_map:
            return []

        allowed_list = sorted(allowed_map.keys())
        candidate_limit = safe_k * 3

        # Branch 1: SQLite FTS5 exact/prefix keyword match restricted to allowed_docs
        fts_expr = build_safe_fts_query(clean_query)

        def _fts_search() -> list[tuple[str, str, str, str]]:
            if not fts_expr:
                return []
            placeholders = ",".join("?" for _ in allowed_list)
            with connect_db(self.db_path) as conn:
                rows = conn.execute(
                    f"""
                    SELECT c.chunk_id, c.doc_id, c.section, c.content
                    FROM knowledge_chunks_fts AS f
                    JOIN knowledge_chunks AS c ON c.id = f.rowid
                    WHERE c.doc_id IN ({placeholders}) AND knowledge_chunks_fts MATCH ?
                    ORDER BY bm25(knowledge_chunks_fts)
                    LIMIT ?
                    """,  # noqa: S608
                    (*allowed_list, fts_expr, candidate_limit),
                ).fetchall()
                return [
                    (str(r["chunk_id"]), str(r["doc_id"]), str(r["section"]), str(r["content"]))
                    for r in rows
                ]

        fts_hits = await run_db(_fts_search)

        # Branch 2: ChromaDB cosine vector search restricted to allowed_docs
        vector_hits: list[tuple[str, str, str, str]] = []
        try:
            q_vecs = await self.ingestor._embed_fn([clean_query])
        except httpx.HTTPError as exc:
            logger.warning("Embedding endpoint unavailable during search, using FTS5 only: %s", exc)
            q_vecs = []

        if q_vecs:
            q_vec = q_vecs[0]

            def _vector_search() -> list[tuple[str, str, str, str]]:
                collection = self.ingestor.get_collection()
                total = collection.count()
                if total == 0:
                    return []
                where_filter: dict[str, Any] = (
                    {"doc_id": allowed_list[0]}
                    if len(allowed_list) == 1
                    else {"doc_id": {"$in": allowed_list}}
                )
                res = collection.query(
                    query_embeddings=[q_vec],
                    n_results=min(max(candidate_limit, 4), total),
                    where=where_filter,
                    include=["documents", "metadatas", "distances"],
                )
                ids = (res.get("ids") or [[]])[0]
                docs = (res.get("documents") or [[]])[0]
                metas = (res.get("metadatas") or [[]])[0]
                dists = (res.get("distances") or [[]])[0]
                out: list[tuple[str, str, str, str]] = []
                for cid, content, meta, dist in zip(ids, docs, metas, dists, strict=False):
                    if dist is not None and float(dist) > MAX_COSINE_DISTANCE:
                        continue
                    meta_dict = meta if isinstance(meta, dict) else {}
                    doc_id = str(meta_dict.get("doc_id", ""))
                    section = str(meta_dict.get("section", "section"))
                    if doc_id in allowed_map and content:
                        out.append((str(cid), doc_id, section, str(content)))
                return out

            vector_hits = await run_db(_vector_search)

        # Reciprocal Rank Fusion + Defense-in-depth ACL verification
        scores: dict[str, float] = {}
        payloads: dict[str, tuple[str, str, str]] = {}

        for ranked_list in (vector_hits, fts_hits):
            for rank, (cid, doc_id, section, content) in enumerate(ranked_list, start=1):
                if doc_id not in allowed_map:
                    continue
                scores[cid] = scores.get(cid, 0.0) + (1.0 / (RRF_K + rank))
                payloads[cid] = (doc_id, section, content)

        ranked_ids = sorted(scores.keys(), key=lambda k: scores[k], reverse=True)[:safe_k]
        return [
            SearchHit(
                chunk_id=cid,
                doc_id=payloads[cid][0],
                source=allowed_map[payloads[cid][0]],
                section=payloads[cid][1],
                content=payloads[cid][2],
                score=round(scores[cid], 6),
            )
            for cid in ranked_ids
        ]


def make_sandbox_sync_hook(ingestor: KnowledgeIngestor) -> NoteChangedHook:
    """Keep Sandbox Notes synchronized with the Knowledge Base under private visibility."""

    async def _on_note_changed(action: str, user_id: str, target: Path) -> None:
        try:
            if action == "delete":
                await ingestor.remove_document_by_path(user_id, target)
            elif action == "upsert" and target.suffix.lower() in SUPPORTED_INGEST_SUFFIXES:
                await ingestor.ingest_file(
                    target,
                    owner_id=user_id,
                    visibility="private",
                )
        except httpx.HTTPError as exc:
            logger.warning("Deferred RAG sync for '%s' (embedding server unreachable): %s", target.name, exc)

    return _on_note_changed


def build_knowledge_tools(
    user: Principal,
    retriever: KnowledgeRetriever,
    citations_sink: list[CitationDTO] | None = None,
) -> list[Any]:
    @tool(
        description=(
            "Tra cứu kho tri thức và ghi chú được cấp quyền (Knowledge Base) bằng Hybrid Search "
            "(ngữ nghĩa Việt-Anh + từ khóa). Nếu lần tìm đầu không thấy thông tin phù hợp, "
            "chỉ thử viết lại câu truy vấn cụ thể hơn tối đa 1 lần."
        )
    )
    async def search_personal_knowledge(
        query: Annotated[
            str,
            Field(description="Câu hỏi hoặc cụm từ khóa cần tìm trong kho tài liệu"),
        ],
        top_k: Annotated[
            int,
            Field(description="Số đoạn trích tối đa cần lấy (1-8, mặc định 4)"),
        ] = 4,
    ) -> str:
        hits = await retriever.search(query, user, top_k=max(1, min(top_k, 8)))
        if not hits:
            return "Không tìm thấy tài liệu liên quan trong phạm vi quyền truy cập hiện tại."

        if citations_sink is not None:
            existing = {(c.source, c.chunk_id) for c in citations_sink}
            for hit in hits:
                key = (hit.source, hit.citation_id)
                if key not in existing:
                    existing.add(key)
                    citations_sink.append(CitationDTO(source=hit.source, chunk_id=hit.citation_id))

        blocks = [f"[{hit.citation_id}]\n{hit.content}" for hit in hits]
        return truncate_tool_output("\n\n---\n\n".join(blocks))

    return [search_personal_knowledge]

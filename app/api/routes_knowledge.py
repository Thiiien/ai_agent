from __future__ import annotations

import asyncio
import re
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from app.api.deps import (
    get_current_user,
    get_knowledge_ingestor,
    get_knowledge_retriever,
    get_settings,
    require_owner,
)
from app.api.schemas import (
    KnowledgeHitDTO,
    KnowledgeIngestRequest,
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
)
from app.core.config import Settings
from app.rag.ingestor import SUPPORTED_INGEST_SUFFIXES, KnowledgeIngestor
from app.rag.retriever import KnowledgeRetriever
from app.security.access_policy import Principal, Visibility

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _sanitize_upload_filename(raw_name: str | None) -> str:
    base = Path(raw_name or "").name.strip()
    cleaned = _SAFE_FILENAME_RE.sub("_", base).lstrip(".")
    if not cleaned:
        raise ValueError("Tên tệp tải lên không hợp lệ.")
    if Path(cleaned).suffix.lower() not in SUPPORTED_INGEST_SUFFIXES:
        allowed = ", ".join(sorted(SUPPORTED_INGEST_SUFFIXES))
        raise ValueError(f"Chỉ hỗ trợ tải lên các định dạng: {allowed}")
    return cleaned


@router.post("/ingest")
async def ingest_knowledge_path(
    req: KnowledgeIngestRequest,
    owner: Principal = Depends(require_owner),
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
) -> dict[str, object]:
    try:
        return await ingestor.ingest_path(
            req.path,
            owner_id=owner.user_id,
            visibility=req.visibility,
            allowed_users=req.allowed_users,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/upload")
async def upload_knowledge_file(
    file: UploadFile = File(...),
    visibility: Visibility = Form(default="private"),
    allowed_users: str = Form(default=""),
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
) -> dict[str, object]:
    try:
        safe_name = _sanitize_upload_filename(file.filename)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    payload = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(payload) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File exceeds 20 MB upload limit",
        )
    if not payload:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty")

    upload_dir = settings.data_dir / "knowledge_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_dir / safe_name
    await asyncio.to_thread(dest.write_bytes, payload)

    parsed_allowed = [u.strip() for u in allowed_users.split(",") if u.strip()]
    try:
        doc_result = await ingestor.ingest_file(
            dest,
            owner_id=owner.user_id,
            visibility=visibility,
            allowed_users=parsed_allowed,
        )
    except (PermissionError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return {"documents": [doc_result], "total_chunks": doc_result["chunks"]}


@router.post("/search", response_model=KnowledgeSearchResponse)
async def search_knowledge_endpoint(
    req: KnowledgeSearchRequest,
    user: Principal = Depends(get_current_user),
    retriever: KnowledgeRetriever = Depends(get_knowledge_retriever),
) -> KnowledgeSearchResponse:
    hits = await retriever.search(req.query, user, top_k=req.top_k)
    return KnowledgeSearchResponse(
        hits=[
            KnowledgeHitDTO(
                chunk_id=h.chunk_id,
                source=h.source,
                section=h.section,
                citation_id=h.citation_id,
                content=h.content,
                score=h.score,
            )
            for h in hits
        ]
    )

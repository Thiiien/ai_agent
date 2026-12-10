from __future__ import annotations

import hmac
from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, Request, status

from app.core.config import Settings
from app.core.llm_client import build_local_chat_client
from app.memory.memory_store import MemoryStore
from app.memory.session_store import SessionStore
from app.rag.ingestor import KnowledgeIngestor
from app.rag.retriever import KnowledgeRetriever
from app.security.access_policy import OWNER_USER_ID, Principal
from app.security.receipts import ReceiptLedger
from app.security.risk_gate import ApprovalStore


@lru_cache(maxsize=1)
def _default_settings() -> Settings:
    return Settings()


def get_settings(request: Request) -> Settings:
    app_settings = getattr(request.app.state, "settings", None)
    if isinstance(app_settings, Settings):
        return app_settings
    return _default_settings()


def _extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def get_current_user(
    authorization: Annotated[str | None, Header()] = None,
    settings: Settings = Depends(get_settings),
) -> Principal:
    token_map = settings.api_tokens
    if not token_map:
        return Principal.from_user_id(OWNER_USER_ID)

    provided = _extract_bearer_token(authorization)
    if provided is not None:
        for expected_token, mapped_user_id in token_map.items():
            if hmac.compare_digest(provided, expected_token):
                return Principal.from_user_id(mapped_user_id)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing Bearer token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_owner(user: Principal = Depends(get_current_user)) -> Principal:
    if not user.is_owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner privilege required",
        )
    return user


def get_session_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> SessionStore:
    store = getattr(request.app.state, "session_store", None)
    if isinstance(store, SessionStore):
        return store
    store = SessionStore(settings.data_dir / "ai_agent.db")
    request.app.state.session_store = store
    return store


def get_memory_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> MemoryStore:
    store = getattr(request.app.state, "memory_store", None)
    if isinstance(store, MemoryStore):
        return store
    store = MemoryStore(settings.data_dir / "ai_agent.db")
    request.app.state.memory_store = store
    return store


def get_knowledge_ingestor(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> KnowledgeIngestor:
    ingestor = getattr(request.app.state, "knowledge_ingestor", None)
    if isinstance(ingestor, KnowledgeIngestor):
        return ingestor
    ingestor = KnowledgeIngestor(settings)
    request.app.state.knowledge_ingestor = ingestor
    return ingestor


def get_knowledge_retriever(
    request: Request,
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
) -> KnowledgeRetriever:
    retriever = getattr(request.app.state, "knowledge_retriever", None)
    if isinstance(retriever, KnowledgeRetriever):
        return retriever
    retriever = KnowledgeRetriever(ingestor)
    request.app.state.knowledge_retriever = retriever
    return retriever


def get_receipt_ledger(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> ReceiptLedger:
    ledger = getattr(request.app.state, "receipt_ledger", None)
    if isinstance(ledger, ReceiptLedger):
        return ledger
    ledger = ReceiptLedger(
        settings.data_dir / "audit_receipts.jsonl",
        settings.data_dir / "keys",
    )
    request.app.state.receipt_ledger = ledger
    return ledger


def get_approval_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> ApprovalStore:
    store = getattr(request.app.state, "approval_store", None)
    if isinstance(store, ApprovalStore):
        return store
    store = ApprovalStore(settings.data_dir / "ai_agent.db")
    request.app.state.approval_store = store
    return store


def get_chat_client(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> Any:
    client = getattr(request.app.state, "chat_client", None)
    if client is not None:
        return client
    client = build_local_chat_client(settings)
    request.app.state.chat_client = client
    return client


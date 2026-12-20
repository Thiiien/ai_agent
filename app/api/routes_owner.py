from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_framework.openai import OpenAIChatCompletionClient
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.agents.assistant import load_prompt_file
from app.api.deps import (
    get_approval_store,
    get_knowledge_ingestor,
    get_memory_store,
    get_receipt_ledger,
    get_session_store,
    get_settings,
    get_user_store,
    is_loopback_request,
    require_owner,
)
from app.api.schemas import (
    OwnerCreateUserRequest,
    OwnerLoginRequest,
    OwnerRotateTokenRequest,
    OwnerSelectModelRequest,
    OwnerSetupRequest,
    OwnerUpdatePolicyRequest,
    OwnerUpdateUserRequest,
    OwnerWebPolicyUpdateRequest,
)
from app.core.config import Settings, is_loopback_host, validate_user_id
from app.core.llm_client import (
    _is_model_listed,
    build_local_chat_client,
    check_local_llm_health,
    close_chat_client,
    inspect_ollama_runtime,
    save_persisted_chat_model,
    validate_knowledge_cutoff,
    warmup_ollama_models,
)
from app.memory.db import connect_db, init_db, run_db
from app.memory.memory_store import MemoryStore
from app.memory.session_store import SessionStore
from app.rag.ingestor import KnowledgeIngestor
from app.rag.retriever import clear_grounded_answer_cache
from app.security.access_policy import Principal
from app.security.qr_svg import build_pairing_qr_bundle, resolve_pairing_base_url
from app.security.receipts import ReceiptLedger, list_recent_receipts, verify_receipt_chain
from app.security.risk_gate import ApprovalStore
from app.security.user_store import UserStore
from app.tools.sandbox import is_sensitive_path, resolve_user_sandbox_path
from app.tools.web_learning import get_runtime_web_policy, save_runtime_web_policy

router = APIRouter(prefix="/api/v1/owner", tags=["owner-console"])

INSPECTABLE_TABLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "users": ("updated_at DESC", ("user_id", "display_name")),
    "sessions": ("updated_at DESC", ("session_id", "user_id", "title", "summary")),
    "user_profiles": ("updated_at DESC", ("user_id", "profile_text")),
    "memories": ("id DESC", ("user_id", "category", "fact")),
    "tasks": ("id DESC", ("user_id", "title", "status", "due_date")),
    "knowledge_documents": ("ingested_at DESC", ("doc_id", "display_source", "owner_id", "visibility")),
    "knowledge_chunks": ("id DESC", ("chunk_id", "doc_id", "section", "content")),
    "pending_approvals": ("created_at DESC", ("approval_id", "session_id", "user_id", "tool_name", "status")),
    "system_settings": ("updated_at DESC", ("key", "value_json")),
    "device_bridges": ("updated_at DESC", ("bridge_id", "display_name", "base_url", "last_health_status")),
    "connected_devices": ("updated_at DESC", ("device_id", "bridge_id", "name", "area", "control_type", "state")),
    "bridge_access_policies": ("updated_at DESC", ("user_id", "bridge_ids_json", "areas_json", "device_ids_json")),
    "bridge_alert_events": ("created_at DESC", ("alert_id", "bridge_id", "device_id", "severity", "title")),
    "companion_devices": ("updated_at DESC", ("device_id", "user_id", "device_name", "platform")),
}


def _sanitize_db_row(table_name: str, raw_row: dict[str, Any]) -> dict[str, Any]:
    row = dict(raw_row)
    if table_name == "users" and "token_hash" in row:
        row["token_hash"] = "[SHA-256 MASKED]" if row["token_hash"] else ""
    if table_name == "device_bridges":
        if "bridge_token" in row:
            row["bridge_token"] = "[MASKED]" if row["bridge_token"] else ""
        if "webhook_secret_hash" in row:
            row["webhook_secret_hash"] = "[SHA-256 MASKED]" if row["webhook_secret_hash"] else ""
    if table_name == "sessions" and isinstance(row.get("state_json"), str):
        val = row["state_json"]
        if len(val) > 240:
            row["state_json"] = f"{val[:240]}... [{len(val)} chars]"
    return row


@router.get("/auth/status")
async def owner_auth_status(
    request: Request,
    settings: Settings = Depends(get_settings),
    user_store: UserStore = Depends(get_user_store),
) -> dict[str, Any]:
    configured = await user_store.has_owner_credential(settings.api_tokens)
    return {
        "configured": configured,
        "loopback_client": is_loopback_request(request),
        "env_owner_configured": "owner" in settings.api_tokens.values(),
    }


@router.post("/auth/setup")
async def owner_auth_setup(
    req: OwnerSetupRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
    user_store: UserStore = Depends(get_user_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    if not is_loopback_request(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="First-time Owner setup is restricted to loopback (127.0.0.1 / ::1).",
        )
    try:
        token = await user_store.bootstrap_owner_token(
            req.token,
            env_tokens=settings.api_tokens,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id="owner",
        session_id="owner-console",
        tool_name="owner_bootstrap",
        risk_tier="high",
        outcome="executed",
        args_obj={"custom_token": bool(req.token)},
        result_obj={"user_id": "owner"},
    )
    qr_payload, qr_svg = build_pairing_qr_bundle(
        base_url=resolve_pairing_base_url(request, settings),
        user_id="owner",
        token=token,
    )
    return {
        "user_id": "owner",
        "token": token,
        "pairing_qr_payload": qr_payload,
        "pairing_qr_svg": qr_svg,
    }


@router.post("/auth/login")
async def owner_auth_login(
    req: OwnerLoginRequest,
    settings: Settings = Depends(get_settings),
    user_store: UserStore = Depends(get_user_store),
) -> dict[str, Any]:
    actor = await user_store.authenticate_token(req.token, settings.api_tokens)
    if actor is None or not actor.is_owner:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Owner access key.",
        )
    return {
        "authenticated": True,
        "user_id": actor.user_id,
        "active_chat_model": settings.local_llm_model_id,
        "embedding_model": settings.local_embedding_model_id,
    }


def _rag_pipeline_summary(settings: Settings) -> dict[str, Any]:
    return {
        "chunker": "parent_child_contextual",
        "child_max_chars": settings.rag_child_max_chars,
        "parent_max_chars": settings.rag_parent_max_chars,
        "query_planner": settings.rag_query_planner,
        "reranker_mode": settings.rag_reranker_mode,
        "reranker_model": settings.rag_reranker_model,
        "reranker_url_configured": bool(settings.rag_reranker_url.strip()),
    }


@router.get("/overview")
async def owner_overview(
    request: Request,
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    user_store: UserStore = Depends(get_user_store),
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
) -> dict[str, Any]:
    db_path = settings.data_dir / "ai_agent.db"
    jsonl_path = settings.data_dir / "audit_receipts.jsonl"
    pub_path = settings.data_dir / "keys" / "agent_ed25519.pub"
    users = await user_store.list_users_with_stats(
        sandbox_dir=settings.sandbox_dir,
        env_tokens=settings.api_tokens,
    )
    llm_health = await check_local_llm_health(settings)

    def _collect_counts() -> dict[str, Any]:
        init_db(db_path)
        with connect_db(db_path) as conn:
            sessions = int(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
            memories = int(conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0])
            tasks = int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
            docs = int(conn.execute("SELECT COUNT(*) FROM knowledge_documents").fetchone()[0])
            chunks = int(conn.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()[0])
            pending = int(
                conn.execute(
                    "SELECT COUNT(*) FROM pending_approvals WHERE status = 'pending'"
                ).fetchone()[0]
            )
        try:
            chroma_vectors = int(ingestor.get_collection().count())
        except Exception:  # noqa: BLE001
            chroma_vectors = 0
        expected_pub = pub_path.read_text(encoding="utf-8").strip() if pub_path.is_file() else None
        audit = verify_receipt_chain(jsonl_path, expected_public_key=expected_pub)
        db_bytes = db_path.stat().st_size if db_path.is_file() else 0
        return {
            "sessions": sessions,
            "memories": memories,
            "tasks": tasks,
            "knowledge_documents": docs,
            "knowledge_chunks": chunks,
            "chroma_vectors": chroma_vectors,
            "pending_approvals": pending,
            "db_size_bytes": db_bytes,
            "audit": audit,
        }

    stats = await run_db(_collect_counts)
    web_policy = await get_runtime_web_policy(db_path, settings)
    sync_task = getattr(request.app.state, "vector_sync_task", None)
    sync_running = bool(
        ingestor.vector_sync_in_progress
        or (sync_task is not None and not sync_task.done())
    )
    vec_status = (
        ingestor.get_vector_sync_status()
        if hasattr(ingestor, "get_vector_sync_status")
        else {
            "vector_collection": ingestor.collection_name,
            "vector_sync_in_progress": sync_running,
            "embedding_circuit_open": False,
            "embedding_circuit_state": "closed",
            "embedding_circuit_remaining_seconds": 0.0,
            "embedding_circuit_last_error": None,
            "retrieval_mode": "hybrid_vector_fts5",
        }
    )
    vec_status["vector_sync_in_progress"] = sync_running
    return {
        "counts": {
            "users": len(users),
            **{k: v for k, v in stats.items() if k != "audit"},
        },
        "audit": stats["audit"],
        "llm": llm_health,
        "active_chat_model": settings.local_llm_model_id,
        "tool_calling_supported": bool(
            getattr(request.app.state, "tool_calling_supported", True)
        ),
        "locked_embedding_model": settings.local_embedding_model_id,
        "embedding_base_url": settings.effective_embedding_base_url,
        "vector_collection": ingestor.collection_name,
        "sqlite_chunks": stats["knowledge_chunks"],
        "chroma_vectors": stats["chroma_vectors"],
        "vector_sync_in_progress": sync_running,
        "embedding_circuit_open": vec_status["embedding_circuit_open"],
        "embedding_circuit_state": vec_status["embedding_circuit_state"],
        "embedding_circuit_remaining_seconds": vec_status["embedding_circuit_remaining_seconds"],
        "embedding_circuit_last_error": vec_status["embedding_circuit_last_error"],
        "vector_sync_status": vec_status,
        "backend_host": settings.backend_host,
        "lan_listening": not is_loopback_host(settings.backend_host),
        "pairing_base_url": resolve_pairing_base_url(request, settings),
        "model_knowledge_cutoff": settings.model_knowledge_cutoff,
        "web_search_html_url": settings.web_search_html_url,
        "web_policy": web_policy.to_dict(),
        "rag_pipeline": _rag_pipeline_summary(settings),
        "soul_prompt": load_prompt_file(
            "SOUL.md",
            knowledge_cutoff=settings.model_knowledge_cutoff,
            configured_root=settings.aegis_runtime_dir,
        ),
    }


@router.get("/models")
async def owner_models_status(
    request: Request,
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    runtime = await inspect_ollama_runtime(settings)
    web_policy = await get_runtime_web_policy(settings.data_dir / "ai_agent.db", settings)
    return {
        **runtime,
        "tool_calling_supported": bool(
            getattr(request.app.state, "tool_calling_supported", True)
        ),
        "embedding_base_url": settings.effective_embedding_base_url,
        "backend_host": settings.backend_host,
        "lan_listening": not is_loopback_host(settings.backend_host),
        "pairing_base_url": resolve_pairing_base_url(request, settings),
        "model_knowledge_cutoff": settings.model_knowledge_cutoff,
        "web_search_html_url": settings.web_search_html_url,
        "web_policy": web_policy.to_dict(),
        "rag_pipeline": _rag_pipeline_summary(settings),
        "soul_prompt": load_prompt_file(
            "SOUL.md",
            knowledge_cutoff=settings.model_knowledge_cutoff,
            configured_root=settings.aegis_runtime_dir,
        ),
    }


@router.get("/web-policy")
async def owner_get_web_policy(
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    policy = await get_runtime_web_policy(settings.data_dir / "ai_agent.db", settings)
    return policy.to_dict()


@router.put("/web-policy")
async def owner_update_web_policy(
    req: OwnerWebPolicyUpdateRequest,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    db_path = settings.data_dir / "ai_agent.db"
    try:
        updated = await save_runtime_web_policy(
            db_path,
            settings,
            enable_web_search=req.enable_web_search,
            allowed_web_domains=req.allowed_web_domains,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="update_web_policy",
        risk_tier="high",
        outcome="executed",
        args_obj=req.model_dump(),
        result_obj=updated.to_dict(),
    )
    return updated.to_dict()


@router.post("/models/select")
async def owner_select_chat_model(
    req: OwnerSelectModelRequest,
    request: Request,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    clean_model = req.model_id.strip()
    if not clean_model:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="model_id cannot be empty.",
        )
    if req.knowledge_cutoff is None:
        clean_cutoff = settings.model_knowledge_cutoff
    else:
        try:
            clean_cutoff = validate_knowledge_cutoff(req.knowledge_cutoff)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    embed_base = settings.local_embedding_model_id.split(":", 1)[0].lower()
    if clean_model.split(":", 1)[0].lower() == embed_base:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Model embedding '{settings.local_embedding_model_id}' bị khóa riêng cho ChromaDB "
                "và không thể dùng làm Model Chat."
            ),
        )

    health = await check_local_llm_health(settings)
    available = health.get("available_models") or []
    if health.get("reachable") and available and not _is_model_listed(clean_model, available):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Model '{clean_model}' chưa được cài trên Local LLM Server.",
        )

    previous_model = settings.local_llm_model_id
    previous_cutoff = settings.model_knowledge_cutoff
    settings.local_llm_model_id = clean_model
    settings.model_knowledge_cutoff = clean_cutoff
    if clean_model != previous_model:
        request.app.state.tool_calling_supported = True
        request.app.state.tool_messages_supported = True
    await save_persisted_chat_model(
        settings.data_dir / "ai_agent.db",
        clean_model,
        knowledge_cutoff=clean_cutoff,
    )
    clear_grounded_answer_cache()

    old_client = getattr(request.app.state, "chat_client", None)
    if old_client is None or getattr(request.app.state, "owns_chat_client", False):
        request.app.state.chat_client = build_local_chat_client(settings)
        request.app.state.owns_chat_client = True
        prev_warmup = getattr(request.app.state, "warmup_task", None)
        if prev_warmup is not None and not prev_warmup.done():
            prev_warmup.cancel()
        request.app.state.warmup_task = asyncio.create_task(warmup_ollama_models(settings))
        await close_chat_client(old_client)
    elif (
        isinstance(old_client, OpenAIChatCompletionClient)
        and getattr(old_client, "client", None) is not None
    ):
        request.app.state.chat_client = OpenAIChatCompletionClient(
            model=clean_model,
            async_client=old_client.client,
        )

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="switch_chat_model",
        risk_tier="medium",
        outcome="executed",
        args_obj={
            "previous_model": previous_model,
            "new_model": clean_model,
            "previous_knowledge_cutoff": previous_cutoff,
            "knowledge_cutoff": clean_cutoff,
        },
        result_obj={
            "active_chat_model": clean_model,
            "model_knowledge_cutoff": clean_cutoff,
        },
    )
    return {
        "previous_model": previous_model,
        "active_chat_model": clean_model,
        "previous_knowledge_cutoff": previous_cutoff,
        "model_knowledge_cutoff": clean_cutoff,
        "tool_calling_supported": bool(
            getattr(request.app.state, "tool_calling_supported", True)
        ),
        "locked_embedding_model": settings.local_embedding_model_id,
    }


@router.get("/users")
async def owner_list_users(
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    user_store: UserStore = Depends(get_user_store),
) -> list[dict[str, Any]]:
    return await user_store.list_users_with_stats(
        sandbox_dir=settings.sandbox_dir,
        env_tokens=settings.api_tokens,
    )


@router.post("/users", status_code=status.HTTP_201_CREATED)
async def owner_create_user(
    req: OwnerCreateUserRequest,
    request: Request,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    user_store: UserStore = Depends(get_user_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        created, plaintext_token = await user_store.create_user(
            req.user_id,
            display_name=req.display_name,
            raw_token=req.token,
            sandbox_dir=settings.sandbox_dir,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="create_user",
        risk_tier="high",
        outcome="executed",
        args_obj={"target_user_id": created["user_id"]},
        result_obj={"created": True},
    )
    qr_payload, qr_svg = build_pairing_qr_bundle(
        base_url=resolve_pairing_base_url(request, settings),
        user_id=created["user_id"],
        token=plaintext_token,
    )
    return {
        "user": created,
        "token": plaintext_token,
        "pairing_qr_payload": qr_payload,
        "pairing_qr_svg": qr_svg,
    }


@router.patch("/users/{target_user_id}")
async def owner_update_user(
    target_user_id: str,
    req: OwnerUpdateUserRequest,
    request: Request,
    owner: Principal = Depends(require_owner),
    user_store: UserStore = Depends(get_user_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        updated = await user_store.update_user(
            target_user_id,
            display_name=req.display_name,
            is_active=req.is_active,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if not updated["is_active"]:
        hub = getattr(request.app.state, "companion_hub", None)
        if hub is not None and hasattr(hub, "disconnect_user_devices"):
            await hub.disconnect_user_devices(updated["user_id"])

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="update_user",
        risk_tier="high",
        outcome="executed",
        args_obj={"target_user_id": updated["user_id"], "is_active": updated["is_active"]},
        result_obj=updated,
    )
    return updated


@router.post("/users/{target_user_id}/rotate-token")
async def owner_rotate_user_token(
    target_user_id: str,
    req: OwnerRotateTokenRequest,
    request: Request,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    user_store: UserStore = Depends(get_user_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        clean_uid = validate_user_id(target_user_id)
        new_token = await user_store.rotate_user_token(clean_uid, raw_token=req.token)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="rotate_user_token",
        risk_tier="high",
        outcome="executed",
        args_obj={"target_user_id": clean_uid},
        result_obj={"rotated": True},
    )
    qr_payload, qr_svg = build_pairing_qr_bundle(
        base_url=resolve_pairing_base_url(request, settings),
        user_id=clean_uid,
        token=new_token,
    )
    return {
        "user_id": clean_uid,
        "token": new_token,
        "pairing_qr_payload": qr_payload,
        "pairing_qr_svg": qr_svg,
    }


@router.delete("/users/{target_user_id}")
async def owner_delete_user(
    target_user_id: str,
    request: Request,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    user_store: UserStore = Depends(get_user_store),
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        purged = await user_store.delete_user_cascade(
            target_user_id,
            ingestor=ingestor,
            sandbox_dir=settings.sandbox_dir,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    hub = getattr(request.app.state, "companion_hub", None)
    if hub is not None and hasattr(hub, "disconnect_user_devices"):
        await hub.disconnect_user_devices(target_user_id.strip(), revoked=True)

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="delete_user",
        risk_tier="high",
        outcome="executed",
        args_obj={"target_user_id": target_user_id},
        result_obj=purged,
    )
    return {"deleted": True, "user_id": target_user_id, "purged": purged}


@router.get("/users/{target_user_id}/data")
async def owner_get_user_data(
    target_user_id: str,
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    memory_store: MemoryStore = Depends(get_memory_store),
) -> dict[str, Any]:
    try:
        clean_uid = validate_user_id(target_user_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    profile = await memory_store.get_profile(clean_uid)
    memories = await memory_store.list_facts(clean_uid, limit=100)
    db_path = settings.data_dir / "ai_agent.db"

    def _load_tasks_and_sandbox() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        init_db(db_path)
        with connect_db(db_path) as conn:
            task_rows = conn.execute(
                "SELECT id, title, status, due_date, created_at, updated_at "
                "FROM tasks WHERE user_id = ? ORDER BY id DESC LIMIT 100",
                (clean_uid,),
            ).fetchall()
            tasks = [dict(r) for r in task_rows]

        files: list[dict[str, Any]] = []
        user_root = (settings.sandbox_dir / clean_uid).resolve()
        if user_root.is_dir():
            for item in sorted(user_root.rglob("*")):
                if item.is_file() and not is_sensitive_path(item, user_root):
                    st = item.stat()
                    files.append(
                        {
                            "path": item.relative_to(user_root).as_posix(),
                            "size_bytes": st.st_size,
                            "modified_at": datetime.fromtimestamp(
                                st.st_mtime, tz=timezone.utc
                            ).isoformat(),
                        }
                    )
        return tasks, files

    tasks, sandbox_files = await run_db(_load_tasks_and_sandbox)
    return {
        "user_id": clean_uid,
        "profile": profile,
        "memories": memories,
        "tasks": tasks,
        "sandbox_files": sandbox_files,
    }


@router.get("/users/{target_user_id}/sandbox-file")
async def owner_read_user_sandbox_file(
    target_user_id: str,
    path: str = Query(min_length=1, max_length=512),
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    try:
        clean_uid = validate_user_id(target_user_id)
        resolved = resolve_user_sandbox_path(settings.sandbox_dir, clean_uid, path)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    if not resolved.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sandbox file not found")

    def _read() -> tuple[str, int]:
        raw = resolved.read_text(encoding="utf-8", errors="replace")
        size = resolved.stat().st_size
        if len(raw) > 20_000:
            raw = f"{raw[:20_000]}\n\n... [Đã cắt bớt tại 20.000 ký tự]"
        return raw, size

    content, size_bytes = await run_db(_read)
    return {
        "user_id": clean_uid,
        "path": path,
        "size_bytes": size_bytes,
        "content": content,
    }


@router.delete("/users/{target_user_id}/memories/{memory_id}")
async def owner_delete_user_memory(
    target_user_id: str,
    memory_id: int,
    owner: Principal = Depends(require_owner),
    memory_store: MemoryStore = Depends(get_memory_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        clean_uid = validate_user_id(target_user_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    deleted = await memory_store.forget_fact(clean_uid, memory_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memory not found")
    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="delete_user_memory",
        risk_tier="medium",
        outcome="executed",
        args_obj={"target_user_id": clean_uid, "memory_id": memory_id},
        result_obj={"deleted": True},
    )
    return {"deleted": True, "user_id": clean_uid, "memory_id": memory_id}


@router.delete("/users/{target_user_id}/tasks/{task_id}")
async def owner_delete_user_task(
    target_user_id: str,
    task_id: int,
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        clean_uid = validate_user_id(target_user_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    db_path = settings.data_dir / "ai_agent.db"

    def _del() -> bool:
        with connect_db(db_path) as conn:
            cur = conn.execute(
                "DELETE FROM tasks WHERE id = ? AND user_id = ?",
                (task_id, clean_uid),
            )
            conn.commit()
            return cur.rowcount > 0

    if not await run_db(_del):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="delete_user_task",
        risk_tier="medium",
        outcome="executed",
        args_obj={"target_user_id": clean_uid, "task_id": task_id},
        result_obj={"deleted": True},
    )
    return {"deleted": True, "user_id": clean_uid, "task_id": task_id}


@router.get("/sessions")
async def owner_list_sessions(
    user_id: str = Query(default="", max_length=64),
    limit: int = Query(default=200, ge=1, le=500),
    _owner: Principal = Depends(require_owner),
    session_store: SessionStore = Depends(get_session_store),
) -> list[dict[str, Any]]:
    return await session_store.list_all_for_owner(user_id=user_id, limit=limit)


@router.get("/sessions/{session_id}")
async def owner_get_session(
    session_id: str,
    _owner: Principal = Depends(require_owner),
    session_store: SessionStore = Depends(get_session_store),
) -> dict[str, Any]:
    try:
        detail = await session_store.get_any_for_owner(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    return detail


@router.delete("/sessions/{session_id}")
async def owner_delete_session(
    session_id: str,
    owner: Principal = Depends(require_owner),
    session_store: SessionStore = Depends(get_session_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        deleted = await session_store.delete_any_for_owner(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id=session_id,
        tool_name="delete_session",
        risk_tier="medium",
        outcome="executed",
        args_obj={"session_id": session_id},
        result_obj={"deleted": True},
    )
    return {"deleted": True, "session_id": session_id}


@router.get("/knowledge/documents")
async def owner_list_knowledge_documents(
    _owner: Principal = Depends(require_owner),
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
) -> list[dict[str, Any]]:
    return await ingestor.list_all_documents()


@router.post("/knowledge/reindex")
async def owner_reindex_knowledge_base(
    owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    summary = await ingestor.reindex_all_documents()
    clear_grounded_answer_cache()
    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="reindex_knowledge_base",
        risk_tier="medium",
        outcome="executed",
        args_obj={
            "child_max_chars": settings.rag_child_max_chars,
            "parent_max_chars": settings.rag_parent_max_chars,
        },
        result_obj=summary,
    )
    return {
        **summary,
        "rag_pipeline": _rag_pipeline_summary(settings),
    }


@router.patch("/knowledge/documents/{doc_id}")
async def owner_update_knowledge_policy(
    doc_id: str,
    req: OwnerUpdatePolicyRequest,
    owner: Principal = Depends(require_owner),
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    try:
        updated = await ingestor.update_document_policy(
            doc_id,
            visibility=req.visibility,
            allowed_users=req.allowed_users,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="update_document_policy",
        risk_tier="high",
        outcome="executed",
        args_obj={
            "doc_id": doc_id,
            "visibility": updated["visibility"],
            "allowed_users": updated["allowed_users"],
        },
        result_obj={"updated": True},
    )
    return updated


@router.delete("/knowledge/documents/{doc_id}")
async def owner_delete_knowledge_document(
    doc_id: str,
    owner: Principal = Depends(require_owner),
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
) -> dict[str, Any]:
    deleted = await ingestor.delete_document_by_id(doc_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id=owner.user_id,
        session_id="owner-console",
        tool_name="delete_knowledge_document",
        risk_tier="high",
        outcome="executed",
        args_obj={"doc_id": doc_id},
        result_obj={"deleted": True},
    )
    return {"deleted": True, "doc_id": doc_id}


@router.get("/approvals")
async def owner_list_approvals(
    status_filter: str = Query(default="all", alias="status", max_length=32),
    limit: int = Query(default=100, ge=1, le=500),
    _owner: Principal = Depends(require_owner),
    approval_store: ApprovalStore = Depends(get_approval_store),
) -> list[dict[str, Any]]:
    return await approval_store.list_all_for_owner(status_filter=status_filter, limit=limit)


@router.get("/receipts")
async def owner_list_receipts(
    limit: int = Query(default=100, ge=1, le=500),
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    jsonl_path = settings.data_dir / "audit_receipts.jsonl"
    pub_path = settings.data_dir / "keys" / "agent_ed25519.pub"

    def _read() -> dict[str, Any]:
        expected_pub = pub_path.read_text(encoding="utf-8").strip() if pub_path.is_file() else None
        verification = verify_receipt_chain(jsonl_path, expected_public_key=expected_pub)
        receipts = list_recent_receipts(jsonl_path, limit=limit)
        return {"verification": verification, "receipts": receipts}

    return await run_db(_read)


@router.get("/db/tables")
async def owner_list_db_tables(
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
    ingestor: KnowledgeIngestor = Depends(get_knowledge_ingestor),
) -> dict[str, Any]:
    db_path = settings.data_dir / "ai_agent.db"

    def _inspect() -> dict[str, Any]:
        init_db(db_path)
        tables_info: list[dict[str, Any]] = []
        with connect_db(db_path) as conn:
            conn.execute("PRAGMA query_only = ON;")
            for tname in INSPECTABLE_TABLES:
                count = int(conn.execute(f"SELECT COUNT(*) FROM {tname}").fetchone()[0])
                cols = [
                    str(c["name"])
                    for c in conn.execute(f"PRAGMA table_info({tname})").fetchall()
                ]
                tables_info.append({"table": tname, "row_count": count, "columns": cols})
        db_size = db_path.stat().st_size if db_path.is_file() else 0
        try:
            chroma_count = int(ingestor.get_collection().count())
        except Exception:  # noqa: BLE001
            chroma_count = 0
        return {
            "db_path": str(db_path),
            "db_size_bytes": db_size,
            "chroma_vectors": chroma_count,
            "tables": tables_info,
        }

    return await run_db(_inspect)


@router.get("/db/tables/{table_name}")
async def owner_browse_db_table(
    table_name: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    q: str = Query(default="", max_length=200),
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    spec = INSPECTABLE_TABLES.get(table_name)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Table '{table_name}' is not in the read-only inspector allowlist.",
        )
    order_by, search_cols = spec
    db_path = settings.data_dir / "ai_agent.db"
    clean_q = q.strip()

    def _browse() -> dict[str, Any]:
        init_db(db_path)
        with connect_db(db_path) as conn:
            conn.execute("PRAGMA query_only = ON;")
            columns = [
                str(c["name"])
                for c in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
            ]
            params: list[Any] = []
            where_sql = ""
            if clean_q and search_cols:
                clauses = [f"CAST({col} AS TEXT) LIKE ?" for col in search_cols]
                where_sql = " WHERE " + " OR ".join(clauses)
                params.extend([f"%{clean_q}%"] * len(search_cols))

            total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM {table_name}{where_sql}",
                    params,
                ).fetchone()[0]
            )
            rows = conn.execute(
                f"SELECT * FROM {table_name}{where_sql} ORDER BY {order_by} LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
            sanitized = [_sanitize_db_row(table_name, dict(r)) for r in rows]
        return {
            "table": table_name,
            "columns": columns,
            "total": total,
            "limit": limit,
            "offset": offset,
            "rows": sanitized,
        }

    return await run_db(_browse)

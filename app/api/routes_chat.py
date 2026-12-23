from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from agent_framework import Message
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse

from app.agents.assistant import (
    assistant_session_tools,
    create_conversational_assistant,
    create_fast_synthesis_assistant,
    create_personal_assistant,
    format_profile_context,
)
from app.agents.router import select_execution_mode, try_solve_pure_arithmetic
from app.agents.workflows import (
    build_plan_execute_review_workflow,
    run_plan_workflow_sync,
    stream_plan_workflow,
)
from app.api.deps import (
    get_approval_store,
    get_bridge_store,
    get_chat_client,
    get_companion_hub,
    get_companion_store,
    get_current_user,
    get_experience_store,
    get_knowledge_retriever,
    get_memory_store,
    get_receipt_ledger,
    get_session_store,
    get_settings,
    resolve_verified_companion_device_id,
)
from app.api.schemas import ChatMetricsDTO, ChatRequest, ChatResponse, CitationDTO
from app.bridges.store import BridgeStore
from app.core.config import Settings
from app.desktop.guards import is_direct_desktop_owner
from app.devices.hub import CompanionRealtimeHub
from app.devices.store import CompanionDeviceStore
from app.experience.store import (
    ExperienceStore,
    format_active_lessons_context,
    infer_active_domains_from_tools,
)
from app.core.llm_client import is_tool_calling_unsupported_error
from app.core.reasoning import (
    ReasoningStreamFilter,
    sanitize_reply_text,
    strip_reasoning_thoughts,
)
from app.core.telemetry import trace_chat_turn
from app.memory.memory_store import MemoryStore
from app.memory.session_store import (
    LoadedSession,
    RollingContextMiddleware,
    SessionStore,
    append_turn_to_session,
    compact_agent_session_history,
    extract_readable_messages,
)
from app.rag.retriever import (
    PLAIN_USER_QUESTION_MARKER,
    GroundedKnowledgeMiddleware,
    KnowledgeRetriever,
    build_grounded_answer_cache_key,
    compute_user_kb_fingerprint,
    is_conversational_fast_path_query,
    is_single_pass_lookup_query,
    is_toolless_lookup_query,
    lookup_cached_grounded_answer,
    prepare_single_pass_research_messages,
    store_cached_grounded_answer,
    sync_session_kb_fingerprint,
    try_build_direct_internal_structured_reply,
)
from app.tools.web_learning import get_runtime_web_policy
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger
from app.security.risk_gate import (
    ApprovalStore,
    RiskGateMiddleware,
    session_has_companion_private_history,
    session_has_private_history,
    session_has_untrusted_external_history,
)
from app.security.secret_guard import (
    contains_secret_or_connection_string,
    redact_inline_secrets,
)

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


def _derive_title(existing_title: str, message: str) -> str:
    if existing_title.strip():
        return existing_title
    compact = " ".join(message.split())
    return compact[:60]


def _format_sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _build_toolless_conversational_extra(profile_ctx: str) -> str:
    note = (
        "## Tool-less Runtime Notice\n"
        "- The active chat model does not support tool/function schemas; reply naturally 100% in the user's language.\n"
        "- For greetings or general conversation, reply directly without mentioning Knowledge Base search.\n"
        "- If asked to create/modify Sandbox files, Tasks, or Memory, politely explain in the user's language "
        "that the active model does not support tool calling yet rather than claiming the action was executed."
    )
    return f"{profile_ctx.strip()}\n\n{note}" if profile_ctx.strip() else note


def _build_plain_messages_from_session(
    loaded: LoadedSession,
    safe_message: str,
    pre_msgs: list[Message] | None = None,
    *,
    max_history_messages: int = 16,
) -> list[Message]:
    prefix_msgs: list[Message] = []
    if loaded.summary.strip():
        prefix_msgs.append(
            Message(
                role="system",
                contents=[f"[Tóm tắt hội thoại trước đó]\n{loaded.summary.strip()}"],
            )
        )
    prior = extract_readable_messages(
        loaded.session.to_dict(),
        skip_stale_assistant=True,
    )
    if max_history_messages > 0:
        prior = prior[-max_history_messages:]
    history = [Message(role=m["role"], contents=[m["text"]]) for m in prior]
    tool_out = ""
    if pre_msgs:
        for msg in pre_msgs:
            if msg.role == "tool":
                for item in msg.contents or []:
                    res = getattr(item, "result", None)
                    if res:
                        tool_out = str(res)
    final_user = (
        f"{tool_out}{PLAIN_USER_QUESTION_MARKER}{safe_message}"
        if tool_out
        else safe_message
    )
    return [*prefix_msgs, *history, Message(role="user", contents=[final_user])]


def _record_pre_kb_direct_turn(
    loaded: LoadedSession,
    safe_message: str,
    pre_msgs: list[Message],
    reply_text: str,
    *,
    tool_messages_supported: bool,
) -> None:
    if not tool_messages_supported:
        append_turn_to_session(loaded.session, safe_message, reply_text)
        return
    in_mem = loaded.session.state.setdefault("in_memory", {})
    if isinstance(in_mem, dict):
        messages = in_mem.setdefault("messages", [])
        if isinstance(messages, list):
            messages.extend(pre_msgs)
            messages.append(
                Message(role="assistant", contents=[reply_text], author_name="FastSynthesisAssistant")
            )


def _build_workflow_context(loaded: LoadedSession, profile_ctx: str) -> str:
    blocks: list[str] = []
    if profile_ctx.strip():
        blocks.append(profile_ctx.strip())
    if loaded.summary.strip():
        blocks.append(f"## Tóm tắt hội thoại trước đó\n{loaded.summary.strip()}")
    prior = extract_readable_messages(
        loaded.session.to_dict(),
        skip_stale_assistant=True,
    )[-4:]
    if prior:
        recent_lines = "\n".join(f"- {m['role']}: {m['text'][:300]}" for m in prior)
        blocks.append(f"## Ngữ cảnh gần nhất trong phiên\n{recent_lines}")
    return "\n\n".join(blocks)


_DESKTOP_SCREENSHOT_URL_RE = re.compile(
    r"/api/v1/owner/desktop/screenshots/dshot_[a-f0-9]{12}\.png"
)


def _missing_desktop_screenshot_markdown(
    session: Any,
    gate: RiskGateMiddleware,
    reply_text: str,
) -> str:
    """Guarantee a captured desktop_screenshot link appears in the reply even if a small local LLM drops it."""
    if not any(c.tool_name == "desktop_screenshot" and c.outcome == "executed" for c in gate.calls):
        return ""
    msgs = getattr(session, "state", {}).get("in_memory", {}).get("messages", [])
    shot_url = ""
    for msg in reversed(msgs):
        if getattr(msg, "role", None) != "tool":
            continue
        for item in getattr(msg, "contents", None) or ():
            res = getattr(item, "result", None)
            if isinstance(res, str):
                m = _DESKTOP_SCREENSHOT_URL_RE.search(res)
                if m:
                    shot_url = m.group(0)
                    break
        if shot_url:
            break
    if not shot_url or shot_url in reply_text:
        return ""
    return f"\n\n![Ảnh chụp màn hình]({shot_url})"


def _append_suffix_to_last_assistant_message(session: Any, suffix: str) -> None:
    if not suffix:
        return
    msgs = getattr(session, "state", {}).get("in_memory", {}).get("messages", [])
    for msg in reversed(msgs):
        if getattr(msg, "role", None) == "assistant":
            contents = getattr(msg, "contents", None)
            if isinstance(contents, list):
                contents.append(suffix)
            return


def _persist_turn_taint_state(session: Any, gate: RiskGateMiddleware) -> None:
    state = getattr(session, "state", None)
    if not isinstance(state, dict):
        return
    if gate.private_data_tainted:
        state["private_data_tainted"] = True
    if gate.companion_private_tainted:
        state["companion_private_tainted"] = True
    if gate.untrusted_web_tainted or gate.untrusted_external_tainted:
        state["untrusted_external_tainted"] = True
    else:
        state.pop("untrusted_external_tainted", None)


async def _prepare_session(
    req: ChatRequest,
    user: Principal,
    store: SessionStore,
    agent: Any,
) -> LoadedSession:
    try:
        return await store.load_or_create(req.session_id, user.user_id, agent)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


async def _resolve_chat_companion_target(
    *,
    request: Request,
    req: ChatRequest,
    user: Principal,
    companion_store: CompanionDeviceStore,
    companion_hub: CompanionRealtimeHub,
    ledger: ReceiptLedger,
) -> tuple[str | None, str | None, bool]:
    raw_did = (request.headers.get("x-companion-device-id") or "").strip()
    sess_ref = (req.session_id or "").strip() or "chat"
    if raw_did:
        verified_did = await resolve_verified_companion_device_id(
            raw_did,
            user=user,
            session_id=sess_ref,
            tool_name="companion_device_chat",
            companion_store=companion_store,
            ledger=ledger,
            online_device_ids=companion_hub.online_device_ids(),
        )
        conn = companion_hub.get_user_connection(user.user_id, verified_did)
        return verified_did, verified_did, bool(conn is not None and conn.capabilities)

    if user.impersonated_by is not None:
        return None, None, False
    conn = companion_hub.get_user_connection(user.user_id)
    if conn is None:
        return None, None, False
    return None, conn.device_id, bool(conn.capabilities)


@dataclass(slots=True)
class _PreparedChatTurn:
    loaded: LoadedSession
    safe_message: str
    secret_in_msg: bool
    exec_mode: str
    arithmetic_reply: str | None
    caller_comp_did: str | None
    target_comp_did: str | None
    kb_fp: str = ""
    kb_changed: bool = False
    profile_ctx: str = ""
    use_conversational_fast: bool = False
    use_single_pass: bool = False


async def _prepare_chat_turn(
    *,
    req: ChatRequest,
    request: Request,
    user: Principal,
    settings: Settings,
    store: SessionStore,
    memory_store: MemoryStore,
    retriever: KnowledgeRetriever,
    ledger: ReceiptLedger,
    approval_store: ApprovalStore,
    bridge_store: BridgeStore,
    companion_store: CompanionDeviceStore,
    companion_hub: CompanionRealtimeHub,
    chat_client: Any,
) -> _PreparedChatTurn:
    caller_comp_did, target_comp_did, has_companion_tools = await _resolve_chat_companion_target(
        request=request,
        req=req,
        user=user,
        companion_store=companion_store,
        companion_hub=companion_hub,
        ledger=ledger,
    )
    probe_agent = create_personal_assistant(
        chat_client,
        knowledge_cutoff=settings.model_knowledge_cutoff,
        configured_root=settings.aegis_runtime_dir,
    )
    loaded = await _prepare_session(req, user, store, probe_agent)
    await approval_store.cancel_pending_for_session(loaded.session_id)
    secret_in_msg = contains_secret_or_connection_string(req.message)
    safe_message = redact_inline_secrets(req.message)
    exec_mode = select_execution_mode(safe_message, req.mode)
    arithmetic_reply = (
        try_solve_pure_arithmetic(safe_message)
        if exec_mode == "fast" and not secret_in_msg
        else None
    )
    if arithmetic_reply is not None:
        return _PreparedChatTurn(
            loaded=loaded,
            safe_message=safe_message,
            secret_in_msg=secret_in_msg,
            exec_mode=exec_mode,
            arithmetic_reply=arithmetic_reply,
            caller_comp_did=caller_comp_did,
            target_comp_did=target_comp_did,
        )

    kb_fp = await compute_user_kb_fingerprint(retriever.db_path, user)
    kb_changed = sync_session_kb_fingerprint(
        loaded.session,
        turn_count=loaded.turn_count,
        current_fp=kb_fp,
    )
    profile_ctx = format_profile_context(await memory_store.get_profile(user.user_id))
    has_connected_devices = await bridge_store.has_authorized_devices(user)
    google_connectors = getattr(request.app.state, "google_connectors", None)
    has_google_connectors = bool(
        google_connectors is not None and await google_connectors.is_connected(user.user_id)
    )
    desktop_hub = getattr(request.app.state, "desktop_node_hub", None)
    has_desktop_tools = bool(
        is_direct_desktop_owner(user)
        and desktop_hub is not None
        and await desktop_hub.is_enabled()
    )
    use_conversational_fast = bool(
        exec_mode == "fast"
        and not secret_in_msg
        and is_conversational_fast_path_query(safe_message)
    )
    use_single_pass = bool(
        not use_conversational_fast
        and exec_mode == "fast"
        and not secret_in_msg
        and not has_connected_devices
        and not has_companion_tools
        and not has_google_connectors
        and not has_desktop_tools
        and not (user.is_owner and (settings.mcp_http_servers or settings.mcp_stdio_servers))
        and is_single_pass_lookup_query(safe_message)
    )
    return _PreparedChatTurn(
        loaded=loaded,
        safe_message=safe_message,
        secret_in_msg=secret_in_msg,
        exec_mode=exec_mode,
        arithmetic_reply=None,
        caller_comp_did=caller_comp_did,
        target_comp_did=target_comp_did,
        kb_fp=kb_fp,
        kb_changed=kb_changed,
        profile_ctx=profile_ctx,
        use_conversational_fast=use_conversational_fast,
        use_single_pass=use_single_pass,
    )


def _merge_instructions_extra(*parts: str) -> str:
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


async def _build_experience_lessons_context(
    experience_store: ExperienceStore | None,
    query: str,
    active_domains: list[str],
) -> str:
    if experience_store is None:
        return ""
    lessons = await experience_store.select_active_lessons_for_turn(
        query,
        active_domains,
        max_items=5,
        max_chars=1500,
    )
    return format_active_lessons_context(lessons, max_items=5, max_chars=1500)


async def _resolve_turn_experience_context(
    experience_store: ExperienceStore | None,
    *,
    query: str,
    profile_ctx: str,
    active_domains: list[str] | None = None,
    db_path: Any = None,
    settings: Settings | None = None,
    web_policy: Any = None,
) -> str:
    if active_domains is not None:
        domains = active_domains
    else:
        policy = web_policy
        if policy is None and db_path is not None and settings is not None:
            policy = await get_runtime_web_policy(db_path, settings)
        enable_web = bool(getattr(policy, "enable_web_search", False))
        domains = ["knowledge", "web"] if enable_web else ["knowledge"]
    lessons_ctx = await _build_experience_lessons_context(
        experience_store,
        query,
        domains,
    )
    return _merge_instructions_extra(profile_ctx, lessons_ctx)


def _build_turn_runtime(
    prep: _PreparedChatTurn,
    *,
    user: Principal,
    settings: Settings,
    retriever: KnowledgeRetriever,
    ledger: ReceiptLedger,
    approval_store: ApprovalStore,
    experience_store: ExperienceStore | None = None,
    chat_client: Any,
    telemetry: Any,
) -> tuple[
    RiskGateMiddleware,
    RollingContextMiddleware,
    GroundedKnowledgeMiddleware,
    list[CitationDTO],
]:
    gate = RiskGateMiddleware(
        user=user,
        session_id=prep.loaded.session_id,
        sandbox_dir=settings.sandbox_dir,
        settings=settings,
        session_has_private_data=session_has_private_history(prep.loaded.session),
        session_has_companion_private_data=session_has_companion_private_history(
            prep.loaded.session
        ),
        session_has_untrusted_external_data=session_has_untrusted_external_history(
            prep.loaded.session
        ),
        companion_device_id=prep.caller_comp_did,
        secret_input_detected=prep.secret_in_msg,
        ledger=ledger,
        approval_store=approval_store,
        experience_store=experience_store,
        telemetry=telemetry,
    )
    citations: list[CitationDTO] = []
    rolling_mw = RollingContextMiddleware(
        chat_client,
        initial_summary=prep.loaded.summary,
        max_history_tokens=settings.max_history_approx_tokens,
        target_post_compact_tokens=settings.target_post_compact_tokens,
        max_history_messages=settings.max_history_messages,
        allow_llm_summary=not (prep.use_single_pass or prep.use_conversational_fast),
    )
    grounded_mw = GroundedKnowledgeMiddleware(
        chat_client,
        kb_changed=prep.kb_changed,
        retriever=retriever,
        user=user,
        citations_sink=citations,
        settings=settings,
        risk_gate=gate,
    )
    return gate, rolling_mw, grounded_mw, citations


@router.post("", response_model=ChatResponse)
async def chat_sync(
    req: ChatRequest,
    request: Request,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    store: SessionStore = Depends(get_session_store),
    memory_store: MemoryStore = Depends(get_memory_store),
    retriever: KnowledgeRetriever = Depends(get_knowledge_retriever),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
    approval_store: ApprovalStore = Depends(get_approval_store),
    experience_store: ExperienceStore = Depends(get_experience_store),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    chat_client: Any = Depends(get_chat_client),
) -> ChatResponse | JSONResponse:
    prep = await _prepare_chat_turn(
        req=req,
        request=request,
        user=user,
        settings=settings,
        store=store,
        memory_store=memory_store,
        retriever=retriever,
        ledger=ledger,
        approval_store=approval_store,
        bridge_store=bridge_store,
        companion_store=companion_store,
        companion_hub=companion_hub,
        chat_client=chat_client,
    )
    loaded = prep.loaded
    safe_message = prep.safe_message
    exec_mode = prep.exec_mode
    if prep.arithmetic_reply is not None:
        with trace_chat_turn(
            session_id=loaded.session_id,
            user_id=user.user_id,
            execution_mode=exec_mode,
            model=settings.local_llm_model_id,
        ) as telemetry:
            append_turn_to_session(loaded.session, safe_message, prep.arithmetic_reply)
            await store.save(
                session_id=loaded.session_id,
                user_id=user.user_id,
                session=loaded.session,
                title=_derive_title(loaded.title, safe_message),
                summary=loaded.summary,
                turn_count=loaded.turn_count + 1,
            )
            return ChatResponse(
                session_id=loaded.session_id,
                status="completed",
                reply=prep.arithmetic_reply,
                execution_mode=exec_mode,
                tool_calls=[],
                citations=[],
                metrics=ChatMetricsDTO(
                    latency_ms=telemetry.latency_ms,
                    model=settings.local_llm_model_id,
                ),
            )

    kb_fp = prep.kb_fp
    kb_changed = prep.kb_changed
    profile_ctx = prep.profile_ctx
    target_comp_did = prep.target_comp_did
    use_conversational_fast = prep.use_conversational_fast
    use_single_pass = prep.use_single_pass

    with trace_chat_turn(
        session_id=loaded.session_id,
        user_id=user.user_id,
        execution_mode=exec_mode,
        model=settings.local_llm_model_id,
    ) as telemetry:
        gate, rolling_mw, grounded_mw, citations = _build_turn_runtime(
            prep,
            user=user,
            settings=settings,
            retriever=retriever,
            ledger=ledger,
            approval_store=approval_store,
            experience_store=experience_store,
            chat_client=chat_client,
            telemetry=telemetry,
        )

        async def _execute_fast_synthesis_sync(
            fast_agent: Any,
            pre_msgs: list[Message] | None = None,
        ) -> str:
            if getattr(request.app.state, "tool_messages_supported", True):
                try:
                    target_input: Any = pre_msgs if pre_msgs is not None else safe_message
                    resp = await fast_agent.run(target_input, session=loaded.session)
                    return sanitize_reply_text(resp.text or "", user_message=safe_message)
                except Exception as exc:
                    if not is_tool_calling_unsupported_error(exc):
                        raise
                    request.app.state.tool_calling_supported = False
                    request.app.state.tool_messages_supported = False
            plain_msgs = _build_plain_messages_from_session(
                loaded,
                safe_message,
                pre_msgs,
                max_history_messages=settings.max_history_messages,
            )
            resp = await fast_agent.run(plain_msgs)
            clean_text = sanitize_reply_text(resp.text or "", user_message=safe_message)
            append_turn_to_session(loaded.session, safe_message, clean_text)
            return clean_text

        async def _run_toolless_fallback_sync() -> str:
            if is_toolless_lookup_query(safe_message):
                pre_msgs, internal_doc = await prepare_single_pass_research_messages(
                    user_message=safe_message,
                    user=user,
                    settings=settings,
                    retriever=retriever,
                    citations_sink=citations,
                    risk_gate=gate,
                    session=loaded.session,
                    kb_changed=kb_changed,
                )
                turn_extra = await _resolve_turn_experience_context(
                    experience_store,
                    query=safe_message,
                    profile_ctx=profile_ctx,
                    db_path=retriever.db_path,
                    settings=settings,
                )
                fast_agent = create_fast_synthesis_assistant(
                    chat_client,
                    instructions_extra=turn_extra,
                    internal_only=internal_doc,
                    knowledge_cutoff=settings.model_knowledge_cutoff,
                    middleware=[rolling_mw, grounded_mw],
                )
                return await _execute_fast_synthesis_sync(fast_agent, pre_msgs)

            conv_agent = create_conversational_assistant(
                chat_client,
                instructions_extra=_build_toolless_conversational_extra(profile_ctx),
                knowledge_cutoff=settings.model_knowledge_cutoff,
                middleware=[rolling_mw, grounded_mw],
            )
            return await _execute_fast_synthesis_sync(conv_agent)

        if use_conversational_fast:
            conv_extra = (
                _build_toolless_conversational_extra(profile_ctx)
                if not getattr(request.app.state, "tool_calling_supported", True)
                else profile_ctx
            )
            conv_agent = create_conversational_assistant(
                chat_client,
                instructions_extra=conv_extra,
                knowledge_cutoff=settings.model_knowledge_cutoff,
                middleware=[rolling_mw, grounded_mw],
            )
            reply_text = await _execute_fast_synthesis_sync(conv_agent)
        elif use_single_pass:
            web_policy = await get_runtime_web_policy(retriever.db_path, settings)
            cache_key = build_grounded_answer_cache_key(
                db_path=retriever.db_path,
                model_id=settings.local_llm_model_id,
                knowledge_cutoff=settings.model_knowledge_cutoff,
                user_id=user.user_id,
                kb_fingerprint=kb_fp,
                enable_web_search=web_policy.enable_web_search,
                allowed_web_domains=web_policy.allowed_web_domains,
                user_message=safe_message,
            )
            cached_hit = lookup_cached_grounded_answer(cache_key)
            if cached_hit is not None:
                reply_text, cached_cits = cached_hit
                citations.extend(cached_cits)
                append_turn_to_session(loaded.session, safe_message, reply_text)
            else:
                pre_msgs, internal_doc = await prepare_single_pass_research_messages(
                    user_message=safe_message,
                    user=user,
                    settings=settings,
                    retriever=retriever,
                    citations_sink=citations,
                    risk_gate=gate,
                    session=loaded.session,
                    kb_changed=kb_changed,
                )
                direct_reply = try_build_direct_internal_structured_reply(
                    safe_message,
                    pre_msgs,
                    internal_doc=internal_doc,
                )
                if direct_reply is not None:
                    reply_text = direct_reply
                    _record_pre_kb_direct_turn(
                        loaded,
                        safe_message,
                        pre_msgs,
                        reply_text,
                        tool_messages_supported=bool(
                            getattr(request.app.state, "tool_messages_supported", True)
                        ),
                    )
                else:
                    turn_extra = await _resolve_turn_experience_context(
                        experience_store,
                        query=safe_message,
                        profile_ctx=profile_ctx,
                        web_policy=web_policy,
                    )
                    fast_agent = create_fast_synthesis_assistant(
                        chat_client,
                        instructions_extra=turn_extra,
                        internal_only=internal_doc,
                        knowledge_cutoff=settings.model_knowledge_cutoff,
                        middleware=[rolling_mw, grounded_mw],
                    )
                    reply_text = await _execute_fast_synthesis_sync(fast_agent, pre_msgs)
                store_cached_grounded_answer(
                    cache_key,
                    reply_text=reply_text,
                    citations=citations,
                )
        elif not getattr(request.app.state, "tool_calling_supported", True):
            reply_text = await _run_toolless_fallback_sync()
        else:
            try:
                async with assistant_session_tools(
                    user,
                    settings,
                    memory_store=memory_store,
                    knowledge_retriever=retriever,
                    citations_sink=citations,
                    risk_gate=gate,
                    user_question_hint=safe_message,
                    companion_hub=companion_hub,
                    companion_device_id=target_comp_did,
                    routine_store=getattr(request.app.state, "routine_store", None),
                    routine_scheduler=getattr(request.app.state, "routine_scheduler", None),
                    morning_digest_composer=getattr(request.app.state, "morning_digest_composer", None),
                    google_connectors=getattr(request.app.state, "google_connectors", None),
                    desktop_hub=getattr(request.app.state, "desktop_node_hub", None),
                ) as tools:
                    turn_extra = await _resolve_turn_experience_context(
                        experience_store,
                        query=safe_message,
                        profile_ctx=profile_ctx,
                        active_domains=infer_active_domains_from_tools(tools),
                    )
                    if exec_mode == "workflow_plan":
                        wf_ctx = _build_workflow_context(loaded, turn_extra)
                        workflow, _ = build_plan_execute_review_workflow(
                            chat_client,
                            instructions_extra=wf_ctx,
                            tools=tools,
                            executor_middleware=[gate],
                            grounded_middleware=grounded_mw,
                            max_plan_steps=settings.max_plan_steps,
                            knowledge_cutoff=settings.model_knowledge_cutoff,
                            configured_root=settings.aegis_runtime_dir,
                        )
                        raw_plan_reply = await run_plan_workflow_sync(workflow, safe_message)
                        if gate.pending_approval is None:
                            reply_text = sanitize_reply_text(
                                raw_plan_reply,
                                user_message=safe_message,
                            )
                            append_turn_to_session(loaded.session, safe_message, reply_text)
                        else:
                            reply_text = strip_reasoning_thoughts(raw_plan_reply)
                    else:
                        agent = create_personal_assistant(
                            chat_client,
                            instructions_extra=turn_extra,
                            tools=tools,
                            middleware=[rolling_mw, gate, grounded_mw],
                            knowledge_cutoff=settings.model_knowledge_cutoff,
                            configured_root=settings.aegis_runtime_dir,
                        )
                        resp = await agent.run(safe_message, session=loaded.session)
                        reply_text = (
                            sanitize_reply_text(resp.text or "", user_message=safe_message)
                            if gate.pending_approval is None
                            else strip_reasoning_thoughts(resp.text or "")
                        )
            except Exception as exc:
                if not is_tool_calling_unsupported_error(exc):
                    raise
                request.app.state.tool_calling_supported = False
                reply_text = await _run_toolless_fallback_sync()

        if gate.pending_approval is None:
            shot_suffix = _missing_desktop_screenshot_markdown(loaded.session, gate, reply_text)
            if shot_suffix:
                reply_text += shot_suffix
                _append_suffix_to_last_assistant_message(loaded.session, shot_suffix)

        if rolling_mw.compacted:
            compact_agent_session_history(
                loaded.session,
                max_tail_tokens=settings.target_post_compact_tokens,
            )

        _persist_turn_taint_state(loaded.session, gate)
        await store.save(
            session_id=loaded.session_id,
            user_id=user.user_id,
            session=loaded.session,
            title=_derive_title(loaded.title, safe_message),
            summary=rolling_mw.summary,
            turn_count=loaded.turn_count + 1,
        )

        if gate.pending_approval is not None:
            appr = gate.pending_approval
            telemetry.status = "pending_approval"
            pending_resp = ChatResponse(
                session_id=loaded.session_id,
                status="pending_approval",
                reply=(
                    f"Hành động '{appr.tool_name}' yêu cầu xác nhận của bạn. "
                    f"Hãy gọi POST /api/v1/approvals/{appr.approval_id}/decide để phê duyệt hoặc từ chối."
                ),
                execution_mode=exec_mode,
                tool_calls=gate.calls,
                citations=citations,
                approval_request=appr,
                metrics=ChatMetricsDTO(
                    latency_ms=telemetry.latency_ms,
                    model=settings.local_llm_model_id,
                ),
            )
            return JSONResponse(
                status_code=status.HTTP_202_ACCEPTED,
                content=pending_resp.model_dump(),
            )

        return ChatResponse(
            session_id=loaded.session_id,
            status="completed",
            reply=reply_text,
            execution_mode=exec_mode,
            tool_calls=gate.calls,
            citations=citations,
            metrics=ChatMetricsDTO(
                latency_ms=telemetry.latency_ms,
                model=settings.local_llm_model_id,
            ),
        )


@router.post("/stream")
async def chat_stream(
    req: ChatRequest,
    request: Request,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    store: SessionStore = Depends(get_session_store),
    memory_store: MemoryStore = Depends(get_memory_store),
    retriever: KnowledgeRetriever = Depends(get_knowledge_retriever),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
    approval_store: ApprovalStore = Depends(get_approval_store),
    experience_store: ExperienceStore = Depends(get_experience_store),
    bridge_store: BridgeStore = Depends(get_bridge_store),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    chat_client: Any = Depends(get_chat_client),
) -> StreamingResponse:
    prep = await _prepare_chat_turn(
        req=req,
        request=request,
        user=user,
        settings=settings,
        store=store,
        memory_store=memory_store,
        retriever=retriever,
        ledger=ledger,
        approval_store=approval_store,
        bridge_store=bridge_store,
        companion_store=companion_store,
        companion_hub=companion_hub,
        chat_client=chat_client,
    )
    loaded = prep.loaded
    safe_message = prep.safe_message
    exec_mode = prep.exec_mode
    arithmetic_reply = prep.arithmetic_reply
    if arithmetic_reply is not None:
        async def _arithmetic_stream() -> AsyncIterator[str]:
            with trace_chat_turn(
                session_id=loaded.session_id,
                user_id=user.user_id,
                execution_mode=exec_mode,
                model=settings.local_llm_model_id,
            ) as telemetry:
                append_turn_to_session(loaded.session, safe_message, arithmetic_reply)
                yield _format_sse("token", {"text": arithmetic_reply})
                await store.save(
                    session_id=loaded.session_id,
                    user_id=user.user_id,
                    session=loaded.session,
                    title=_derive_title(loaded.title, safe_message),
                    summary=loaded.summary,
                    turn_count=loaded.turn_count + 1,
                )
                yield _format_sse(
                    "done",
                    {
                        "session_id": loaded.session_id,
                        "status": "completed",
                        "execution_mode": exec_mode,
                        "tool_calls": [],
                        "citations": [],
                        "metrics": {
                            "latency_ms": telemetry.latency_ms,
                            "model": settings.local_llm_model_id,
                        },
                    },
                )

        return StreamingResponse(_arithmetic_stream(), media_type="text/event-stream")

    kb_fp = prep.kb_fp
    kb_changed = prep.kb_changed
    profile_ctx = prep.profile_ctx
    target_comp_did = prep.target_comp_did
    use_conversational_fast = prep.use_conversational_fast
    use_single_pass = prep.use_single_pass

    async def _event_stream() -> AsyncIterator[str]:
        with trace_chat_turn(
            session_id=loaded.session_id,
            user_id=user.user_id,
            execution_mode=exec_mode,
            model=settings.local_llm_model_id,
        ) as telemetry:
            gate, rolling_mw, grounded_mw, citations = _build_turn_runtime(
                prep,
                user=user,
                settings=settings,
                retriever=retriever,
                ledger=ledger,
                approval_store=approval_store,
                experience_store=experience_store,
                chat_client=chat_client,
                telemetry=telemetry,
            )
            collected_reply: list[str] = []

            async def _stream_fast_synthesis(
                fast_agent: Any,
                pre_msgs: list[Message] | None = None,
            ) -> AsyncIterator[str]:
                if getattr(request.app.state, "tool_messages_supported", True):
                    try:
                        sse_filter = ReasoningStreamFilter()
                        emitted_parts: list[str] = []
                        target_input: Any = pre_msgs if pre_msgs is not None else safe_message
                        async for update in fast_agent.run(
                            target_input,
                            session=loaded.session,
                            stream=True,
                        ):
                            chunk = sse_filter.feed(update.text or "")
                            if chunk:
                                emitted_parts.append(chunk)
                                yield chunk
                        tail_chunk = sse_filter.flush()
                        if tail_chunk:
                            emitted_parts.append(tail_chunk)
                            yield tail_chunk
                        if not emitted_parts:
                            yield sanitize_reply_text("", user_message=safe_message)
                        return
                    except Exception as exc:
                        if not is_tool_calling_unsupported_error(exc):
                            raise
                        request.app.state.tool_calling_supported = False
                        request.app.state.tool_messages_supported = False
                plain_msgs = _build_plain_messages_from_session(
                    loaded,
                    safe_message,
                    pre_msgs,
                    max_history_messages=settings.max_history_messages,
                )
                sse_filter = ReasoningStreamFilter()
                plain_parts: list[str] = []
                async for update in fast_agent.run(plain_msgs, stream=True):
                    chunk = sse_filter.feed(update.text or "")
                    if chunk:
                        plain_parts.append(chunk)
                        yield chunk
                tail_chunk = sse_filter.flush()
                if tail_chunk:
                    plain_parts.append(tail_chunk)
                    yield tail_chunk
                if not plain_parts:
                    fallback_chunk = sanitize_reply_text("", user_message=safe_message)
                    plain_parts.append(fallback_chunk)
                    yield fallback_chunk
                append_turn_to_session(loaded.session, safe_message, "".join(plain_parts))

            async def _stream_toolless_fallback() -> AsyncIterator[str]:
                if is_toolless_lookup_query(safe_message):
                    pre_msgs, internal_doc = await prepare_single_pass_research_messages(
                        user_message=safe_message,
                        user=user,
                        settings=settings,
                        retriever=retriever,
                        citations_sink=citations,
                        risk_gate=gate,
                        session=loaded.session,
                        kb_changed=kb_changed,
                    )
                    while gate.sse_events:
                        ev_name, ev_data = gate.sse_events.pop(0)
                        yield _format_sse(ev_name, ev_data)
                    turn_extra = await _resolve_turn_experience_context(
                        experience_store,
                        query=safe_message,
                        profile_ctx=profile_ctx,
                        db_path=retriever.db_path,
                        settings=settings,
                    )
                    fast_agent = create_fast_synthesis_assistant(
                        chat_client,
                        instructions_extra=turn_extra,
                        internal_only=internal_doc,
                        knowledge_cutoff=settings.model_knowledge_cutoff,
                        middleware=[rolling_mw, grounded_mw],
                    )
                    async for chunk in _stream_fast_synthesis(fast_agent, pre_msgs):
                        yield _format_sse("token", {"text": chunk})
                    return

                conv_agent = create_conversational_assistant(
                    chat_client,
                    instructions_extra=_build_toolless_conversational_extra(profile_ctx),
                    knowledge_cutoff=settings.model_knowledge_cutoff,
                    middleware=[rolling_mw, grounded_mw],
                )
                async for chunk in _stream_fast_synthesis(conv_agent):
                    yield _format_sse("token", {"text": chunk})

            if use_conversational_fast:
                conv_extra = (
                    _build_toolless_conversational_extra(profile_ctx)
                    if not getattr(request.app.state, "tool_calling_supported", True)
                    else profile_ctx
                )
                conv_agent = create_conversational_assistant(
                    chat_client,
                    instructions_extra=conv_extra,
                    knowledge_cutoff=settings.model_knowledge_cutoff,
                    middleware=[rolling_mw, grounded_mw],
                )
                async for chunk in _stream_fast_synthesis(conv_agent):
                    yield _format_sse("token", {"text": chunk})
            elif use_single_pass:
                web_policy = await get_runtime_web_policy(retriever.db_path, settings)
                cache_key = build_grounded_answer_cache_key(
                    db_path=retriever.db_path,
                    model_id=settings.local_llm_model_id,
                    knowledge_cutoff=settings.model_knowledge_cutoff,
                    user_id=user.user_id,
                    kb_fingerprint=kb_fp,
                    enable_web_search=web_policy.enable_web_search,
                    allowed_web_domains=web_policy.allowed_web_domains,
                    user_message=safe_message,
                )
                cached_hit = lookup_cached_grounded_answer(cache_key)
                if cached_hit is not None:
                    cached_reply, cached_cits = cached_hit
                    citations.extend(cached_cits)
                    append_turn_to_session(loaded.session, safe_message, cached_reply)
                    yield _format_sse("token", {"text": cached_reply})
                else:
                    pre_msgs, internal_doc = await prepare_single_pass_research_messages(
                        user_message=safe_message,
                        user=user,
                        settings=settings,
                        retriever=retriever,
                        citations_sink=citations,
                        risk_gate=gate,
                        session=loaded.session,
                        kb_changed=kb_changed,
                    )
                    while gate.sse_events:
                        ev_name, ev_data = gate.sse_events.pop(0)
                        yield _format_sse(ev_name, ev_data)
                    direct_reply = try_build_direct_internal_structured_reply(
                        safe_message,
                        pre_msgs,
                        internal_doc=internal_doc,
                    )
                    if direct_reply is not None:
                        _record_pre_kb_direct_turn(
                            loaded,
                            safe_message,
                            pre_msgs,
                            direct_reply,
                            tool_messages_supported=bool(
                                getattr(request.app.state, "tool_messages_supported", True)
                            ),
                        )
                        yield _format_sse("token", {"text": direct_reply})
                        final_streamed = direct_reply
                    else:
                        turn_extra = await _resolve_turn_experience_context(
                            experience_store,
                            query=safe_message,
                            profile_ctx=profile_ctx,
                            web_policy=web_policy,
                        )
                        fast_agent = create_fast_synthesis_assistant(
                            chat_client,
                            instructions_extra=turn_extra,
                            internal_only=internal_doc,
                            knowledge_cutoff=settings.model_knowledge_cutoff,
                            middleware=[rolling_mw, grounded_mw],
                        )
                        streamed_parts: list[str] = []
                        async for chunk in _stream_fast_synthesis(fast_agent, pre_msgs):
                            streamed_parts.append(chunk)
                            yield _format_sse("token", {"text": chunk})
                        final_streamed = "".join(streamed_parts)
                    store_cached_grounded_answer(
                        cache_key,
                        reply_text=final_streamed,
                        citations=citations,
                    )
            elif not getattr(request.app.state, "tool_calling_supported", True):
                async for sse_chunk in _stream_toolless_fallback():
                    yield sse_chunk
            else:
                try:
                    async with assistant_session_tools(
                        user,
                        settings,
                        memory_store=memory_store,
                        knowledge_retriever=retriever,
                        citations_sink=citations,
                        risk_gate=gate,
                        user_question_hint=safe_message,
                        companion_hub=companion_hub,
                        companion_device_id=target_comp_did,
                        routine_store=getattr(request.app.state, "routine_store", None),
                        routine_scheduler=getattr(request.app.state, "routine_scheduler", None),
                        morning_digest_composer=getattr(request.app.state, "morning_digest_composer", None),
                        google_connectors=getattr(request.app.state, "google_connectors", None),
                        desktop_hub=getattr(request.app.state, "desktop_node_hub", None),
                    ) as tools:
                        turn_extra = await _resolve_turn_experience_context(
                            experience_store,
                            query=safe_message,
                            profile_ctx=profile_ctx,
                            active_domains=infer_active_domains_from_tools(tools),
                        )
                        if exec_mode == "workflow_plan":
                            wf_ctx = _build_workflow_context(loaded, turn_extra)
                            workflow, _ = build_plan_execute_review_workflow(
                                chat_client,
                                instructions_extra=wf_ctx,
                                tools=tools,
                                executor_middleware=[gate],
                                grounded_middleware=grounded_mw,
                                max_plan_steps=settings.max_plan_steps,
                                knowledge_cutoff=settings.model_knowledge_cutoff,
                                configured_root=settings.aegis_runtime_dir,
                            )
                            async for ev_type, payload in stream_plan_workflow(workflow, safe_message):
                                while gate.sse_events:
                                    ev_name, ev_data = gate.sse_events.pop(0)
                                    yield _format_sse(ev_name, ev_data)
                                if gate.pending_approval is not None:
                                    break
                                if ev_type == "token":
                                    collected_reply.append(str(payload.get("text", "")))
                                yield _format_sse(ev_type, payload)
                            if gate.pending_approval is None:
                                if not collected_reply:
                                    fallback_chunk = sanitize_reply_text(
                                        "",
                                        user_message=safe_message,
                                    )
                                    collected_reply.append(fallback_chunk)
                                    yield _format_sse("token", {"text": fallback_chunk})
                                append_turn_to_session(loaded.session, safe_message, "".join(collected_reply))
                        else:
                            agent = create_personal_assistant(
                                chat_client,
                                instructions_extra=turn_extra,
                                tools=tools,
                                middleware=[rolling_mw, gate, grounded_mw],
                                knowledge_cutoff=settings.model_knowledge_cutoff,
                                configured_root=settings.aegis_runtime_dir,
                            )
                            sse_filter = ReasoningStreamFilter()
                            emitted_tokens: list[str] = []
                            async for update in agent.run(safe_message, session=loaded.session, stream=True):
                                while gate.sse_events:
                                    ev_name, ev_data = gate.sse_events.pop(0)
                                    yield _format_sse(ev_name, ev_data)
                                chunk = sse_filter.feed(update.text or "")
                                if chunk:
                                    emitted_tokens.append(chunk)
                                    yield _format_sse("token", {"text": chunk})
                            tail_chunk = sse_filter.flush()
                            if tail_chunk:
                                emitted_tokens.append(tail_chunk)
                                yield _format_sse("token", {"text": tail_chunk})
                            if not emitted_tokens and gate.pending_approval is None:
                                fallback_chunk = sanitize_reply_text("", user_message=safe_message)
                                emitted_tokens.append(fallback_chunk)
                                yield _format_sse("token", {"text": fallback_chunk})
                            if gate.pending_approval is None:
                                shot_suffix = _missing_desktop_screenshot_markdown(
                                    loaded.session, gate, "".join(emitted_tokens)
                                )
                                if shot_suffix:
                                    emitted_tokens.append(shot_suffix)
                                    _append_suffix_to_last_assistant_message(loaded.session, shot_suffix)
                                    yield _format_sse("token", {"text": shot_suffix})

                        while gate.sse_events:
                            ev_name, ev_data = gate.sse_events.pop(0)
                            yield _format_sse(ev_name, ev_data)
                except Exception as exc:
                    if not is_tool_calling_unsupported_error(exc):
                        raise
                    request.app.state.tool_calling_supported = False
                    async for sse_chunk in _stream_toolless_fallback():
                        yield sse_chunk

            if rolling_mw.compacted:
                compact_agent_session_history(
                    loaded.session,
                    max_tail_tokens=settings.target_post_compact_tokens,
                )

            _persist_turn_taint_state(loaded.session, gate)
            await store.save(
                session_id=loaded.session_id,
                user_id=user.user_id,
                session=loaded.session,
                title=_derive_title(loaded.title, safe_message),
                summary=rolling_mw.summary,
                turn_count=loaded.turn_count + 1,
            )

            # Close SSE stream immediately upon approval_required (stateless pause in SQLite)
            if gate.pending_approval is not None:
                telemetry.status = "pending_approval"
                return

            yield _format_sse(
                "done",
                {
                    "session_id": loaded.session_id,
                    "status": "completed",
                    "execution_mode": exec_mode,
                    "tool_calls": [c.model_dump() for c in gate.calls],
                    "citations": [c.model_dump() for c in citations],
                    "metrics": {
                        "latency_ms": telemetry.latency_ms,
                        "model": settings.local_llm_model_id,
                    },
                },
            )

    return StreamingResponse(_event_stream(), media_type="text/event-stream")

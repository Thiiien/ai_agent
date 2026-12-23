from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from app.agents.assistant import assistant_session_tools, create_personal_assistant
from app.api.deps import (
    get_approval_store,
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
    require_owner,
    resolve_verified_companion_device_id,
)
from app.api.schemas import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    AuditVerifyResponse,
    PendingApprovalItemDTO,
)
from app.core.config import Settings
from app.core.reasoning import sanitize_reply_text
from app.desktop.guards import CURATED_DESKTOP_TOOLS
from app.devices.hub import CompanionRealtimeHub
from app.devices.store import CompanionDeviceStore
from app.devices.tools import COMPANION_DEVICE_TOOL_NAMES
from app.experience.store import ExperienceStore
from app.memory.db import run_db
from app.memory.memory_store import MemoryStore
from app.memory.session_store import SessionStore, extract_readable_messages
from app.rag.retriever import KnowledgeRetriever
from app.security.access_policy import Principal
from app.security.receipts import ReceiptLedger, receipt_hash, verify_receipt_chain
from app.security.risk_gate import (
    ApprovalStore,
    RiskGateMiddleware,
    session_has_private_history,
    session_has_untrusted_external_history,
)

router = APIRouter(prefix="/api/v1", tags=["security"])


def _extract_tool_text(raw_output: Any) -> str:
    if isinstance(raw_output, list):
        return "".join(str(getattr(item, "text", item)) for item in raw_output)
    return str(raw_output) if raw_output is not None else ""


@router.get("/approvals/pending", response_model=list[PendingApprovalItemDTO])
async def list_pending_approvals(
    user: Principal = Depends(get_current_user),
    approval_store: ApprovalStore = Depends(get_approval_store),
) -> list[PendingApprovalItemDTO]:
    items = await approval_store.list_pending(user)
    return [PendingApprovalItemDTO(**item) for item in items]


@router.post("/approvals/{approval_id}/decide", response_model=ApprovalDecisionResponse)
async def decide_approval(
    approval_id: str,
    req: ApprovalDecisionRequest,
    request: Request,
    x_companion_device_id: Annotated[
        str | None, Header(alias="X-Companion-Device-Id")
    ] = None,
    user: Principal = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    approval_store: ApprovalStore = Depends(get_approval_store),
    experience_store: ExperienceStore = Depends(get_experience_store),
    ledger: ReceiptLedger = Depends(get_receipt_ledger),
    session_store: SessionStore = Depends(get_session_store),
    memory_store: MemoryStore = Depends(get_memory_store),
    retriever: KnowledgeRetriever = Depends(get_knowledge_retriever),
    companion_store: CompanionDeviceStore = Depends(get_companion_store),
    companion_hub: CompanionRealtimeHub = Depends(get_companion_hub),
    chat_client: Any = Depends(get_chat_client),
) -> ApprovalDecisionResponse:
    item = await approval_store.get_by_id(approval_id)
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Approval request not found",
        )

    requires_owner = bool(item["requires_owner"])
    target_uid = str(item["user_id"])
    tool_name = str(item["tool_name"])
    companion_did = str(item.get("companion_device_id") or "").strip() or None
    raw_caller_did = (x_companion_device_id or "").strip() or None
    is_companion_bound = bool(companion_did or tool_name in COMPANION_DEVICE_TOOL_NAMES)

    if (
        user.impersonated_by is not None
        or (is_companion_bound and user.user_id != target_uid)
        or (requires_owner and not user.is_owner)
        or (not user.is_owner and user.user_id != target_uid)
    ):
        denial_reason = (
            "X-Act-As-User impersonation cannot decide Approval Requests"
            if user.impersonated_by is not None
            else (
                "Only the owning User may decide Companion Device Approval Requests"
                if is_companion_bound and user.user_id != target_uid
                else "Unauthorized approval attempt"
            )
        )
        await ledger.append_receipt(
            receipt_type="human.approval.v1",
            user_id=user.user_id,
            session_id=str(item["session_id"]),
            tool_name=tool_name,
            risk_tier=str(item["risk_tier"]),
            outcome="denied",
            args_obj={"approval_id": approval_id, "decision": req.decision},
            result_obj=denial_reason,
            impersonated_by=user.impersonated_by,
            device_id=companion_did or raw_caller_did,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=denial_reason,
        )

    caller_comp_did = await resolve_verified_companion_device_id(
        raw_caller_did,
        user=user,
        session_id=str(item["session_id"]),
        tool_name=tool_name,
        companion_store=companion_store,
        ledger=ledger,
        receipt_type="human.approval.v1",
        online_device_ids=companion_hub.online_device_ids(),
        args_obj={"approval_id": approval_id, "decision": req.decision},
    )
    effective_device_id = companion_did or caller_comp_did

    if item["status"] != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Approval request is no longer pending (status='{item['status']}')",
        )

    decision_status = "approved" if req.decision == "approve" else "rejected"
    human_rec = await ledger.append_receipt(
        receipt_type="human.approval.v1",
        user_id=user.user_id,
        session_id=str(item["session_id"]),
        tool_name=tool_name,
        risk_tier=str(item["risk_tier"]),
        outcome=decision_status,
        args_obj={"approval_id": approval_id, "arguments": item["arguments"]},
        result_obj={"decision": req.decision, "reason": req.reason},
        impersonated_by=user.impersonated_by,
        device_id=effective_device_id,
    )
    parent_ref = receipt_hash(human_rec)

    marked = await approval_store.mark_decided(
        approval_id,
        decision_status=decision_status,
        reason=req.reason,
        approval_receipt_hash=parent_ref,
    )
    if not marked:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Approval request expired or was already decided",
        )

    session_principal = Principal.from_user_id(target_uid)
    agent = create_personal_assistant(
        chat_client,
        knowledge_cutoff=settings.model_knowledge_cutoff,
        configured_root=settings.aegis_runtime_dir,
    )
    raw_session_id = str(item["session_id"])
    # Shared-room Voice Station approvals escalate to Owner; keep Owner's decision in an
    # Owner-scoped approval session so Owner never claims or writes into the shared_room voice:* session.
    effective_session_id = (
        f"approval:{approval_id}" if raw_session_id.startswith("voice:") else raw_session_id
    )
    loaded = await session_store.load_or_create(effective_session_id, target_uid, agent)

    tool_output = ""
    exec_seq: int | None = None
    if req.decision == "approve":
        async with assistant_session_tools(
            session_principal,
            settings,
            memory_store=memory_store,
            knowledge_retriever=retriever,
            include_disabled_web_tools=True,
            companion_hub=companion_hub,
            companion_device_id=companion_did,
            routine_store=getattr(request.app.state, "routine_store", None),
            routine_scheduler=getattr(request.app.state, "routine_scheduler", None),
            morning_digest_composer=getattr(request.app.state, "morning_digest_composer", None),
            google_connectors=getattr(request.app.state, "google_connectors", None),
            desktop_hub=getattr(request.app.state, "desktop_node_hub", None),
        ) as tools:
            by_name = {t.name: t for t in tools}
            target_tool = by_name.get(tool_name)
            if target_tool is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Tool '{tool_name}' is no longer available",
                )
            try:
                raw_res = await target_tool.invoke(arguments=item["arguments"])
            except PermissionError as exc:
                await ledger.append_receipt(
                    receipt_type="agent.tool_call.v1",
                    user_id=target_uid,
                    session_id=loaded.session_id,
                    tool_name=tool_name,
                    risk_tier=str(item["risk_tier"]),
                    outcome="denied",
                    args_obj=item["arguments"],
                    result_obj=str(exc),
                    parent_approval_ref=parent_ref,
                    impersonated_by=user.impersonated_by,
                    device_id=effective_device_id,
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=str(exc),
                ) from exc
            except (ValueError, RuntimeError) as exc:
                await ledger.append_receipt(
                    receipt_type="agent.tool_call.v1",
                    user_id=target_uid,
                    session_id=loaded.session_id,
                    tool_name=tool_name,
                    risk_tier=str(item["risk_tier"]),
                    outcome="error",
                    args_obj=item["arguments"],
                    result_obj=str(exc),
                    parent_approval_ref=parent_ref,
                    impersonated_by=user.impersonated_by,
                    device_id=effective_device_id,
                )
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=str(exc),
                ) from exc
            tool_output = _extract_tool_text(raw_res)

        exec_rec = await ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id=target_uid,
            session_id=loaded.session_id,
            tool_name=tool_name,
            risk_tier=str(item["risk_tier"]),
            outcome="executed",
            args_obj=item["arguments"],
            result_obj=tool_output,
            parent_approval_ref=parent_ref,
            impersonated_by=user.impersonated_by,
            device_id=effective_device_id,
        )
        exec_seq = int(exec_rec["sequence"])
        followup_prompt = (
            f"[Hệ thống: Yêu cầu phê duyệt {approval_id} cho công cụ '{item['tool_name']}' "
            f"đã được CHẤP THUẬN và thực thi thành công. Kết quả: {tool_output}]. "
            "Hãy thông báo ngắn gọn kết quả hoàn tất cho người dùng."
        )
    else:
        reason_note = req.reason.strip() or "Người dùng không chấp thuận thực hiện."
        followup_prompt = (
            f"[Hệ thống: Yêu cầu phê duyệt {approval_id} cho công cụ '{item['tool_name']}' "
            f"đã bị TỪ CHỐI. Lý do: {reason_note}]. "
            "Hãy xác nhận chưa thực hiện thao tác đó và đề xuất phương án thay thế an toàn hơn."
        )

    prior_user_msgs = [
        m["text"]
        for m in extract_readable_messages(loaded.session.to_dict())
        if m["role"] == "user" and not m["text"].startswith("[Hệ thống:")
    ]
    latest_user_msg = prior_user_msgs[-1] if prior_user_msgs else "Xin chào"
    next_pending_approval: PendingApprovalItemDTO | None = None

    if req.decision == "approve" and tool_name in CURATED_DESKTOP_TOOLS:
        continuation_prompt = (
            f"[Hệ thống: Yêu cầu phê duyệt {approval_id} cho công cụ '{item['tool_name']}' "
            f"đã được CHẤP THUẬN và thực thi thành công. Kết quả: {tool_output}]. "
            f"Yêu cầu ban đầu của người dùng là: {latest_user_msg!r}. "
            "Nếu yêu cầu vẫn còn bước desktop tiếp theo chưa xong (ví dụ chụp desktop_snapshot "
            "để lấy @ref rồi gọi desktop_type/desktop_click), hãy gọi công cụ tiếp theo ngay; "
            "nếu mọi bước đã hoàn tất thì thông báo ngắn gọn bằng ngôn ngữ của người dùng."
        )
        try:
            next_gate = RiskGateMiddleware(
                user=session_principal,
                session_id=loaded.session_id,
                approval_store=approval_store,
                ledger=ledger,
                experience_store=experience_store,
                session_has_private_data=session_has_private_history(loaded.session),
                session_has_untrusted_external_data=session_has_untrusted_external_history(loaded.session),
                companion_device_id=effective_device_id,
            )
            async with assistant_session_tools(
                session_principal,
                settings,
                memory_store=memory_store,
                knowledge_retriever=retriever,
                risk_gate=next_gate,
                user_question_hint=latest_user_msg,
                companion_hub=companion_hub,
                companion_device_id=companion_did,
                desktop_hub=getattr(request.app.state, "desktop_node_hub", None),
            ) as next_tools:
                cont_agent = create_personal_assistant(
                    chat_client,
                    tools=next_tools,
                    middleware=[next_gate],
                    knowledge_cutoff=settings.model_knowledge_cutoff,
                    configured_root=settings.aegis_runtime_dir,
                )
                resp = await cont_agent.run(continuation_prompt, session=loaded.session)
                if next_gate.pending_approval is not None:
                    pa = next_gate.pending_approval
                    next_pending_approval = PendingApprovalItemDTO(
                        approval_id=pa.approval_id,
                        session_id=pa.session_id,
                        user_id=pa.user_id,
                        tool_name=pa.tool_name,
                        arguments=pa.arguments,
                        risk_tier=pa.risk_tier,
                        requires_owner=pa.requires_owner,
                        status="pending",
                        created_at=pa.created_at,
                        expires_at=pa.expires_at,
                        taint_source=pa.taint_source,
                        companion_device_id=pa.companion_device_id,
                    )
                    clean_reply = (
                        f"Đã thực thi '{item['tool_name']}' thành công. "
                        f"Bước tiếp theo '{pa.tool_name}' đang tạm dừng chờ bạn phê duyệt."
                    )
                else:
                    clean_reply = sanitize_reply_text(resp.text or "", user_message=latest_user_msg)
        except Exception:  # noqa: BLE001
            clean_reply = f"Đã phê duyệt và thực thi '{item['tool_name']}' hoàn tất. {tool_output}".strip()
    else:
        try:
            resp = await agent.run(followup_prompt, session=loaded.session)
            clean_reply = sanitize_reply_text(resp.text or "", user_message=latest_user_msg)
        except Exception:  # noqa: BLE001
            clean_reply = (
                f"Đã phê duyệt và thực thi '{item['tool_name']}' hoàn tất. {tool_output}".strip()
                if req.decision == "approve"
                else f"Đã từ chối thực hiện '{item['tool_name']}'."
            )
    await session_store.save(
        session_id=loaded.session_id,
        user_id=target_uid,
        session=loaded.session,
        title=loaded.title or f"Approval {approval_id}",
        summary=loaded.summary,
        turn_count=loaded.turn_count + 1,
    )
    return ApprovalDecisionResponse(
        approval_id=approval_id,
        session_id=loaded.session_id,
        status=decision_status,
        tool_output=tool_output,
        reply=clean_reply,
        approval_receipt_seq=int(human_rec["sequence"]),
        execution_receipt_seq=exec_seq,
        pending_approval=next_pending_approval,
    )


@router.get("/audit/verify", response_model=AuditVerifyResponse)
async def verify_audit_ledger(
    _owner: Principal = Depends(require_owner),
    settings: Settings = Depends(get_settings),
) -> AuditVerifyResponse:
    jsonl_path = settings.data_dir / "audit_receipts.jsonl"
    pub_path = settings.data_dir / "keys" / "agent_ed25519.pub"
    expected_pub = pub_path.read_text(encoding="utf-8").strip() if pub_path.is_file() else None
    result = await run_db(
        lambda: verify_receipt_chain(jsonl_path, expected_public_key=expected_pub)
    )
    return AuditVerifyResponse(**result)

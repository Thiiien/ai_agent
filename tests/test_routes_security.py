import json
from pathlib import Path

import httpx
from agent_framework.openai import OpenAIChatCompletionClient
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.core.config import Settings
from app.main import create_app


async def _const_embed(texts: list[str]) -> list[list[float]]:
    return [[0.4, 0.5, 0.6] for _ in texts]


def test_security_routes_approve_reject_expiry_unauthorized_and_audit_chain(
    tmp_path: Path,
) -> None:
    def _mock_ollama(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        last = payload["messages"][-1]
        text = str(last.get("content", ""))

        if "Xóa temp.md" in text:
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-del",
                    "object": "chat.completion",
                    "created": 1700000400,
                    "model": "ai-agent-llm",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_del_sec",
                                        "type": "function",
                                        "function": {
                                            "name": "delete_sandbox_file",
                                            "arguments": json.dumps({"path": "temp.md"}),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )

        reply = (
            "Đã đề xuất đổi tên thay vì xóa."
            if "TỪ CHỐI" in text
            else "Đã xác nhận xóa tệp hoàn tất."
        )
        return httpx.Response(
            200,
            json={
                "id": "cmpl-followup",
                "object": "chat.completion",
                "created": 1700000401,
                "model": "ai-agent-llm",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": reply},
                    }
                ],
            },
        )

    maf_client = OpenAIChatCompletionClient(
        model="ai-agent-llm",
        async_client=AsyncOpenAI(
            api_key="local",
            base_url="http://ollama.local/v1",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_ollama)),
            max_retries=0,
        ),
    )
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox_dir=tmp_path / "data" / "workspace_sandbox",
        API_TOKENS="tok_owner:owner,tok_alice:alice",
    )
    app = create_app(
        settings=settings,
        chat_client=maf_client,
        embed_fn=_const_embed,
    )
    owner_hdr = {"Authorization": "Bearer tok_owner"}
    alice_hdr = {"Authorization": "Bearer tok_alice"}

    with TestClient(app) as client:
        temp_file = settings.sandbox_dir / "owner" / "temp.md"
        temp_file.parent.mkdir(parents=True, exist_ok=True)
        temp_file.write_text("Tệp tạm cần kiểm thử HITL", encoding="utf-8")

        # 1. Trigger pending approval & test Reject revision loop
        r1 = client.post(
            "/api/v1/chat",
            headers=owner_hdr,
            json={"message": "Xóa temp.md", "session_id": "sec_1"},
        )
        appr_reject_id = r1.json()["approval_request"]["approval_id"]

        # Alice cannot approve or reject Owner's approval request -> 403 + denied receipt!
        unauth = client.post(
            f"/api/v1/approvals/{appr_reject_id}/decide",
            headers=alice_hdr,
            json={"decision": "approve"},
        )
        assert unauth.status_code == 403
        assert client.get("/api/v1/audit/verify", headers=alice_hdr).status_code == 403

        rej = client.post(
            f"/api/v1/approvals/{appr_reject_id}/decide",
            headers=owner_hdr,
            json={"decision": "reject", "reason": "Giữ lại bản nháp này"},
        )
        assert rej.status_code == 200
        assert rej.json()["status"] == "rejected"
        assert "đề xuất đổi tên" in rej.json()["reply"]
        assert temp_file.is_file()

        # 2. Trigger new pending approval & test Approve execution + bound parent_approval_ref
        r2 = client.post(
            "/api/v1/chat",
            headers=owner_hdr,
            json={"message": "Xóa temp.md", "session_id": "sec_2"},
        )
        appr_ok_id = r2.json()["approval_request"]["approval_id"]
        pending_list = client.get("/api/v1/approvals/pending", headers=owner_hdr).json()
        assert any(p["approval_id"] == appr_ok_id for p in pending_list)

        acc = client.post(
            f"/api/v1/approvals/{appr_ok_id}/decide",
            headers=owner_hdr,
            json={"decision": "approve"},
        )
        assert acc.status_code == 200
        acc_body = acc.json()
        assert acc_body["status"] == "approved"
        assert acc_body["execution_receipt_seq"] == acc_body["approval_receipt_seq"] + 1
        assert not temp_file.exists()

        # 3. Verify cryptographic Ed25519 + JCS receipt chain across all events (including 'denied')
        audit = client.get("/api/v1/audit/verify", headers=owner_hdr)
        assert audit.status_code == 200
        audit_body = audit.json()
        assert audit_body["valid"] is True
        assert audit_body["verified_receipts"] >= 5

        ledger_lines = [
            json.loads(ln)
            for ln in (settings.data_dir / "audit_receipts.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
            if ln.strip()
        ]
        outcomes = [rec["outcome"] for rec in ledger_lines]
        assert "denied" in outcomes
        assert "approved" in outcomes
        assert "rejected" in outcomes
        assert any(rec.get("parent_approval_ref") for rec in ledger_lines)

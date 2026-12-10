import asyncio
import json
from pathlib import Path

from app.security.receipts import ReceiptLedger, receipt_hash, verify_receipt_chain


async def test_receipt_ledger_concurrent_signing_and_tamper_detection(tmp_path: Path) -> None:
    jsonl_path = tmp_path / "audit_receipts.jsonl"
    keys_dir = tmp_path / "keys"
    ledger = ReceiptLedger(jsonl_path, keys_dir)

    # Concurrent appends must serialize cleanly without sequence forks
    await asyncio.gather(
        ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id="owner",
            session_id="s1",
            tool_name="get_current_datetime",
            risk_tier="low",
            outcome="executed",
            args_obj={},
            result_obj="2026-12-10",
        ),
        ledger.append_receipt(
            receipt_type="agent.tool_call.v1",
            user_id="alice",
            session_id="s2",
            tool_name="read_sandbox_file",
            risk_tier="low",
            outcome="denied",
            args_obj={"path": "../../.env"},
            result_obj="AccessDenied",
        ),
    )
    appr_rec = await ledger.append_receipt(
        receipt_type="human.approval.v1",
        user_id="owner",
        session_id="s1",
        tool_name="delete_sandbox_file",
        risk_tier="high",
        outcome="approved",
        args_obj={"approval_id": "appr_1"},
        result_obj={"decision": "approve"},
    )
    await ledger.append_receipt(
        receipt_type="agent.tool_call.v1",
        user_id="owner",
        session_id="s1",
        tool_name="delete_sandbox_file",
        risk_tier="high",
        outcome="executed",
        args_obj={"path": "draft.md"},
        result_obj="deleted",
        parent_approval_ref=receipt_hash(appr_rec),
    )

    pub_key = (keys_dir / "agent_ed25519.pub").read_text(encoding="utf-8").strip()
    verified = verify_receipt_chain(jsonl_path, expected_public_key=pub_key)
    assert verified == {"valid": True, "verified_receipts": 4, "error": None}

    raw_lines = jsonl_path.read_text(encoding="utf-8").splitlines()
    # Raw sensitive argument '../../.env' must NOT appear in plaintext audit log (hashed via JCS!)
    assert "../../.env" not in jsonl_path.read_text(encoding="utf-8")

    # 1. Tamper a field in receipt #1 -> signature fails immediately
    tampered = json.loads(raw_lines[1])
    tampered["outcome"] = "executed"
    tampered_path = tmp_path / "tampered_field.jsonl"
    tampered_path.write_text(
        "\n".join([raw_lines[0], json.dumps(tampered), *raw_lines[2:]]) + "\n",
        encoding="utf-8",
    )
    res_field = verify_receipt_chain(tampered_path)
    assert res_field["valid"] is False
    assert res_field["verified_receipts"] == 1

    # 2. Delete middle receipt #1 -> sequence & hash chain break detected at index 1
    deleted_path = tmp_path / "deleted_line.jsonl"
    deleted_path.write_text("\n".join([raw_lines[0], *raw_lines[2:]]) + "\n", encoding="utf-8")
    res_del = verify_receipt_chain(deleted_path)
    assert res_del["valid"] is False
    assert res_del["verified_receipts"] == 1

    # 3. Swap order of receipts #2 and #3 -> breaks chain immediately
    swapped_path = tmp_path / "swapped.jsonl"
    swapped_path.write_text(
        "\n".join([raw_lines[0], raw_lines[1], raw_lines[3], raw_lines[2]]) + "\n",
        encoding="utf-8",
    )
    res_swap = verify_receipt_chain(swapped_path)
    assert res_swap["valid"] is False

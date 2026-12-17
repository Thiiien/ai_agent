from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from jcs import canonicalize
from nacl.exceptions import CryptoError
from nacl.signing import SigningKey, VerifyKey

ReceiptType = Literal["agent.tool_call.v1", "human.approval.v1", "owner.admin.v1"]
ReceiptOutcome = Literal[
    "executed",
    "denied",
    "pending_approval",
    "approved",
    "rejected",
    "error",
    "spoken",
    "suppressed_quiet_hours",
    "suppressed_cooldown",
    "suppressed_disabled",
    "suppressed_non_arrival",
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def b64url_nopad(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64url_nopad_decode(encoded: str) -> bytes:
    if not isinstance(encoded, str) or not encoded or "=" in encoded:
        raise ValueError("Invalid unpadded base64url string")
    pad = "=" * ((-len(encoded)) % 4)
    raw = base64.urlsafe_b64decode(encoded + pad)
    if b64url_nopad(raw) != encoded:
        raise ValueError("Non-canonical base64url encoding")
    return raw


def sha256_canonical(obj: Any) -> str:
    return f"sha256:{hashlib.sha256(canonicalize(obj)).hexdigest()}"


def receipt_hash(receipt: Mapping[str, Any]) -> str:
    return sha256_canonical(dict(receipt))


def load_or_create_ed25519_keypair(keys_dir: Path) -> tuple[SigningKey, str]:
    keys_dir.mkdir(parents=True, exist_ok=True)
    priv_path = keys_dir / "agent_ed25519.key"
    pub_path = keys_dir / "agent_ed25519.pub"

    if priv_path.is_file():
        seed = b64url_nopad_decode(priv_path.read_text(encoding="utf-8").strip())
        signing_key = SigningKey(seed)
    else:
        signing_key = SigningKey.generate()
        priv_path.write_text(b64url_nopad(bytes(signing_key)), encoding="utf-8")

    pub_b64 = b64url_nopad(bytes(signing_key.verify_key))
    if not pub_path.is_file() or pub_path.read_text(encoding="utf-8").strip() != pub_b64:
        pub_path.write_text(pub_b64, encoding="utf-8")
    return signing_key, pub_b64


class ReceiptLedger:
    """Append-only RFC 8785 JCS + PureEdDSA (Ed25519) hash-chained audit receipt ledger."""

    def __init__(self, jsonl_path: Path, keys_dir: Path) -> None:
        self.jsonl_path = jsonl_path
        self.keys_dir = keys_dir
        self._lock = asyncio.Lock()
        self._signing_key: SigningKey | None = None
        self._public_key_b64: str = ""

    def _ensure_keys(self) -> tuple[SigningKey, str]:
        if self._signing_key is None:
            self._signing_key, self._public_key_b64 = load_or_create_ed25519_keypair(self.keys_dir)
        return self._signing_key, self._public_key_b64

    async def append_receipt(
        self,
        *,
        receipt_type: ReceiptType,
        user_id: str,
        session_id: str,
        tool_name: str,
        risk_tier: str,
        outcome: ReceiptOutcome,
        args_obj: Any,
        result_obj: Any,
        parent_approval_ref: str | None = None,
        impersonated_by: str | None = None,
        device_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            return await asyncio.to_thread(
                self._append_sync,
                receipt_type=receipt_type,
                user_id=user_id,
                session_id=session_id,
                tool_name=tool_name,
                risk_tier=risk_tier,
                outcome=outcome,
                args_obj=args_obj,
                result_obj=result_obj,
                parent_approval_ref=parent_approval_ref,
                impersonated_by=impersonated_by,
                device_id=device_id,
                metadata=metadata,
            )

    def _append_sync(
        self,
        *,
        receipt_type: ReceiptType,
        user_id: str,
        session_id: str,
        tool_name: str,
        risk_tier: str,
        outcome: ReceiptOutcome,
        args_obj: Any,
        result_obj: Any,
        parent_approval_ref: str | None,
        impersonated_by: str | None,
        device_id: str | None,
        metadata: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        signing_key, pub_b64 = self._ensure_keys()
        self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)

        sequence = 0
        prev_hash: str | None = None
        if self.jsonl_path.is_file():
            lines = [
                ln.strip()
                for ln in self.jsonl_path.read_text(encoding="utf-8").splitlines()
                if ln.strip()
            ]
            if lines:
                last_rec = json.loads(lines[-1])
                last_seq = last_rec.get("sequence")
                if type(last_seq) is not int:
                    raise ValueError("Corrupted audit ledger tail sequence")
                sequence = last_seq + 1
                prev_hash = receipt_hash(last_rec)

        payload: dict[str, Any] = {
            "type": receipt_type,
            "user_id": user_id,
            "session_id": session_id,
            "tool_name": tool_name,
            "risk_tier": risk_tier,
            "outcome": outcome,
            "args_hash": sha256_canonical(args_obj),
            "result_hash": sha256_canonical(result_obj),
            "parent_approval_ref": parent_approval_ref,
            "timestamp": _utc_now_iso(),
            "sequence": sequence,
            "previous_receipt_hash": prev_hash,
        }
        if impersonated_by is not None:
            payload["impersonated_by"] = impersonated_by
        if device_id is not None and str(device_id).strip():
            payload["device_id"] = str(device_id).strip()
        if metadata:
            payload["metadata"] = dict(metadata)
        sig_bytes = signing_key.sign(canonicalize(payload)).signature
        full_receipt = {
            **payload,
            "signature": {
                "alg": "EdDSA",
                "sig": b64url_nopad(sig_bytes),
                "public_key": pub_b64,
            },
        }
        with self.jsonl_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(full_receipt, ensure_ascii=False) + "\n")
        return full_receipt


def verify_receipt_chain(
    jsonl_path: Path,
    *,
    expected_public_key: str | None = None,
) -> dict[str, Any]:
    if not jsonl_path.is_file():
        return {"valid": True, "verified_receipts": 0, "error": None}

    lines = [
        ln.strip()
        for ln in jsonl_path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    if not lines:
        return {"valid": True, "verified_receipts": 0, "error": None}

    prev_hash: str | None = None
    for idx, line in enumerate(lines):
        try:
            rec = json.loads(line)
            if not isinstance(rec, dict):
                raise ValueError("Receipt entry is not a JSON object")

            seq = rec.get("sequence")
            if type(seq) is not int or seq != idx:
                raise ValueError(f"Expected sequence {idx}, got {seq!r}")

            if rec.get("previous_receipt_hash") != prev_hash:
                raise ValueError("Broken previous_receipt_hash chain link")

            sig_block = rec.get("signature")
            if not isinstance(sig_block, dict) or sig_block.get("alg") != "EdDSA":
                raise ValueError("Missing or unsupported signature block")

            pub_b64 = sig_block.get("public_key")
            if not isinstance(pub_b64, str):
                raise ValueError("Missing public_key")
            if expected_public_key is not None and pub_b64 != expected_public_key:
                raise ValueError("Receipt signed by unexpected public key")

            pub_bytes = b64url_nopad_decode(pub_b64)
            sig_bytes = b64url_nopad_decode(str(sig_block.get("sig", "")))
            if len(pub_bytes) != 32 or len(sig_bytes) != 64:
                raise ValueError("Invalid Ed25519 key or signature byte length")

            unsigned_payload = {k: v for k, v in rec.items() if k != "signature"}
            VerifyKey(pub_bytes).verify(canonicalize(unsigned_payload), sig_bytes)
            prev_hash = receipt_hash(rec)
        except (CryptoError, ValueError, TypeError, json.JSONDecodeError) as exc:
            return {
                "valid": False,
                "verified_receipts": idx,
                "error": f"Receipt #{idx} verification failed: {exc}",
            }

    return {"valid": True, "verified_receipts": len(lines), "error": None}


def list_recent_receipts(jsonl_path: Path, *, limit: int = 100) -> list[dict[str, Any]]:
    if not jsonl_path.is_file():
        return []
    lines = [
        ln.strip()
        for ln in jsonl_path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    sliced = lines[-max(1, min(limit, 500)) :]
    parsed: list[dict[str, Any]] = []
    for raw in reversed(sliced):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                parsed.append(obj)
        except json.JSONDecodeError:
            continue
    return parsed

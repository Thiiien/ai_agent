from __future__ import annotations

import argparse
import asyncio

from app.core.config import Settings
from app.security.receipts import ReceiptLedger
from app.security.user_store import UserStore


async def reset_owner_key_cli(custom_token: str | None = None, settings: Settings | None = None) -> str:
    cfg = settings or Settings()
    cfg.ensure_data_dirs()
    store = UserStore(cfg.data_dir / "ai_agent.db")
    new_token = await store.reset_owner_token(custom_token)
    ledger = ReceiptLedger(cfg.data_dir / "audit_receipts.jsonl", cfg.data_dir / "keys")
    await ledger.append_receipt(
        receipt_type="owner.admin.v1",
        user_id="owner",
        session_id="cli",
        tool_name="reset_owner_key_cli",
        risk_tier="high",
        outcome="executed",
        args_obj={"source": "local_cli"},
        result_obj={"user_id": "owner", "token_rotated": True},
    )
    return new_token


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset or rotate the local Owner Console access key.")
    parser.add_argument(
        "--token",
        default=None,
        help="Optional custom Owner key (>= 12 chars). Omit to generate a secure random key.",
    )
    args = parser.parse_args()
    token = asyncio.run(reset_owner_key_cli(args.token))
    print("=== Owner Access Key Reset Complete ===")
    print(f"Owner Key (save now, shown once): {token}")


if __name__ == "__main__":
    main()

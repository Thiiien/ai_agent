from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence

import uvicorn

from bridges.reference_custom_bridge.driver import create_reference_custom_bridge


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bridges.reference_custom_bridge",
        description="Run the standalone Aegis Reference Custom Hardware Device Bridge.",
    )
    parser.add_argument("--bridge-id", default=os.environ.get("AEGIS_BRIDGE_ID", "custom_workbench"))
    parser.add_argument(
        "--display-name",
        default=os.environ.get("AEGIS_BRIDGE_NAME", "Cầu nối Thiết bị Bàn Kỹ thuật Tự phát triển"),
    )
    parser.add_argument("--host", default=os.environ.get("AEGIS_BRIDGE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("AEGIS_BRIDGE_PORT", "9110")))
    parser.add_argument("--base-url", default=os.environ.get("AEGIS_BRIDGE_BASE_URL", ""))
    parser.add_argument("--bridge-token", default=os.environ.get("AEGIS_BRIDGE_TOKEN", ""))
    parser.add_argument(
        "--webhook-secret",
        default=os.environ.get("AEGIS_BRIDGE_WEBHOOK_SECRET", ""),
    )
    parser.add_argument("--core-url", default=os.environ.get("AEGIS_CORE_URL", ""))
    parser.add_argument("--owner-token", default=os.environ.get("AEGIS_OWNER_TOKEN", ""))
    parser.add_argument(
        "--print-catalog",
        action="store_true",
        help="Print normalized Connected Device catalog JSON and exit.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    token = (args.bridge_token or "").strip()
    if not token:
        print(
            "Error: --bridge-token or AEGIS_BRIDGE_TOKEN is required.",
            file=sys.stderr,
        )
        return 2

    base_url = (args.base_url or f"http://{args.host}:{args.port}").strip()
    bridge = create_reference_custom_bridge(
        bridge_id=args.bridge_id,
        display_name=args.display_name,
        bridge_token=token,
        webhook_secret=args.webhook_secret,
        base_url=base_url,
        core_url=args.core_url,
    )

    if args.print_catalog:
        devices = asyncio.run(bridge.list_devices())
        print(
            json.dumps(
                {"bridge_id": bridge.bridge_id, "devices": devices},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.core_url.strip() and args.owner_token.strip():
        asyncio.run(
            bridge.register_with_core(
                owner_token=args.owner_token,
                core_url=args.core_url,
                sync=False,
            )
        )

    uvicorn.run(bridge.app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

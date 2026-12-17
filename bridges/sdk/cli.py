from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Sequence

import uvicorn

from bridges.sdk.bridge import AegisDeviceBridge


def add_common_bridge_cli_args(
    parser: argparse.ArgumentParser,
    *,
    default_bridge_id: str,
    default_display_name: str,
    default_port: str,
) -> argparse.ArgumentParser:
    parser.add_argument(
        "--bridge-id",
        default=os.environ.get("AEGIS_BRIDGE_ID", default_bridge_id),
    )
    parser.add_argument(
        "--display-name",
        default=os.environ.get("AEGIS_BRIDGE_NAME", default_display_name),
    )
    parser.add_argument("--host", default=os.environ.get("AEGIS_BRIDGE_HOST", "127.0.0.1"))
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("AEGIS_BRIDGE_PORT", default_port)),
    )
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


def run_bridge_cli(
    parser: argparse.ArgumentParser,
    build_bridge: Callable[[argparse.Namespace, str, str], AegisDeviceBridge | int],
    argv: Sequence[str] | None = None,
) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parser.parse_args(argv)
    bridge_token = (args.bridge_token or "").strip()
    if not bridge_token:
        print("Error: --bridge-token or AEGIS_BRIDGE_TOKEN is required.", file=sys.stderr)
        return 2

    base_url = (args.base_url or f"http://{args.host}:{args.port}").strip()
    built = build_bridge(args, base_url, bridge_token)
    if isinstance(built, int):
        return built

    if args.print_catalog:
        devices = asyncio.run(built.list_devices())
        print(
            json.dumps(
                {"bridge_id": built.bridge_id, "devices": devices},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.core_url.strip() and args.owner_token.strip():
        try:
            asyncio.run(
                built.register_with_core(
                    owner_token=args.owner_token,
                    core_url=args.core_url,
                    sync=False,
                )
            )
        except RuntimeError as exc:
            print(
                f"Warning: {exc}; will retry registration once Assistant Core is reachable.",
                file=sys.stderr,
            )

    uvicorn.run(built.app, host=args.host, port=args.port)
    return 0

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence

import uvicorn

from bridges.home_assistant.bridge import create_home_assistant_bridge


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bridges.home_assistant",
        description="Run the standalone Aegis Home Assistant Device Bridge.",
    )
    parser.add_argument("--bridge-id", default=os.environ.get("AEGIS_BRIDGE_ID", "home_assistant"))
    parser.add_argument(
        "--display-name",
        default=os.environ.get("AEGIS_BRIDGE_NAME", "Cầu nối Home Assistant"),
    )
    parser.add_argument("--host", default=os.environ.get("AEGIS_BRIDGE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("AEGIS_BRIDGE_PORT", "9120")))
    parser.add_argument("--base-url", default=os.environ.get("AEGIS_BRIDGE_BASE_URL", ""))
    parser.add_argument("--bridge-token", default=os.environ.get("AEGIS_BRIDGE_TOKEN", ""))
    parser.add_argument(
        "--webhook-secret",
        default=os.environ.get("AEGIS_BRIDGE_WEBHOOK_SECRET", ""),
    )
    parser.add_argument("--ha-url", default=os.environ.get("HA_BASE_URL", "http://127.0.0.1:8123"))
    parser.add_argument("--ha-token", default=os.environ.get("HA_ACCESS_TOKEN", ""))
    parser.add_argument("--ha-event-secret", default=os.environ.get("HA_EVENT_SECRET", ""))
    parser.add_argument("--alarm-code", default=os.environ.get("HA_ALARM_CODE", ""))
    parser.add_argument("--core-url", default=os.environ.get("AEGIS_CORE_URL", ""))
    parser.add_argument("--owner-token", default=os.environ.get("AEGIS_OWNER_TOKEN", ""))
    parser.add_argument(
        "--print-catalog",
        action="store_true",
        help="Discover Home Assistant entities, print normalized Connected Device catalog JSON, and exit.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_arg_parser().parse_args(argv)
    bridge_token = (args.bridge_token or "").strip()
    if not bridge_token:
        print(
            "Error: --bridge-token or AEGIS_BRIDGE_TOKEN is required.",
            file=sys.stderr,
        )
        return 2
    ha_token = (args.ha_token or "").strip()
    if not ha_token:
        print(
            "Error: --ha-token or HA_ACCESS_TOKEN is required.",
            file=sys.stderr,
        )
        return 2

    base_url = (args.base_url or f"http://{args.host}:{args.port}").strip()
    bridge = create_home_assistant_bridge(
        bridge_id=args.bridge_id,
        display_name=args.display_name,
        bridge_token=bridge_token,
        webhook_secret=args.webhook_secret,
        ha_url=args.ha_url,
        ha_token=ha_token,
        ha_event_secret=args.ha_event_secret,
        alarm_code=args.alarm_code,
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

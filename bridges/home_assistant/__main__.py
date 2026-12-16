from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from bridges.home_assistant.bridge import HomeAssistantBridge
from bridges.sdk import AegisDeviceBridge, add_common_bridge_cli_args, run_bridge_cli


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bridges.home_assistant",
        description="Run the standalone Aegis Home Assistant Device Bridge.",
    )
    add_common_bridge_cli_args(
        parser,
        default_bridge_id="home_assistant",
        default_display_name="Cầu nối Home Assistant",
        default_port="9120",
    )
    parser.add_argument("--ha-url", default=os.environ.get("HA_BASE_URL", "http://127.0.0.1:8123"))
    parser.add_argument("--ha-token", default=os.environ.get("HA_ACCESS_TOKEN", ""))
    parser.add_argument("--ha-event-secret", default=os.environ.get("HA_EVENT_SECRET", ""))
    parser.add_argument("--alarm-code", default=os.environ.get("HA_ALARM_CODE", ""))
    return parser


def _build_ha_bridge(
    args: argparse.Namespace,
    base_url: str,
    bridge_token: str,
) -> AegisDeviceBridge | int:
    ha_token = (args.ha_token or "").strip()
    if not ha_token:
        print("Error: --ha-token or HA_ACCESS_TOKEN is required.", file=sys.stderr)
        return 2
    return HomeAssistantBridge(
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
        owner_token=args.owner_token,
    )


def main(argv: Sequence[str] | None = None) -> int:
    return run_bridge_cli(build_arg_parser(), _build_ha_bridge, argv)


if __name__ == "__main__":
    raise SystemExit(main())

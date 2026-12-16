from __future__ import annotations

import argparse
from collections.abc import Sequence

from bridges.reference_custom_bridge.driver import ReferenceCustomBridge
from bridges.sdk import add_common_bridge_cli_args, run_bridge_cli


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bridges.reference_custom_bridge",
        description="Run the standalone Aegis Reference Custom Hardware Device Bridge.",
    )
    return add_common_bridge_cli_args(
        parser,
        default_bridge_id="custom_workbench",
        default_display_name="Cầu nối Thiết bị Bàn Kỹ thuật Tự phát triển",
        default_port="9110",
    )


def main(argv: Sequence[str] | None = None) -> int:
    return run_bridge_cli(
        build_arg_parser(),
        lambda args, base_url, bridge_token: ReferenceCustomBridge(
            bridge_id=args.bridge_id,
            display_name=args.display_name,
            bridge_token=bridge_token,
            webhook_secret=args.webhook_secret,
            base_url=base_url,
            core_url=args.core_url,
            owner_token=args.owner_token,
        ),
        argv,
    )


if __name__ == "__main__":
    raise SystemExit(main())

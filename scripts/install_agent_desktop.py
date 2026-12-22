from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from desktop_node.installer import (
    DEFAULT_AGENT_DESKTOP_VERSION,
    RELEASE_BASE_URL,
    InstallerError,
    install_agent_desktop,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python scripts/install_agent_desktop.py",
        description="Download, SHA-256 verify, and install the official agent-desktop binary.",
    )
    parser.add_argument(
        "--version",
        default=DEFAULT_AGENT_DESKTOP_VERSION,
        help=f"Pinned agent-desktop release version (default: {DEFAULT_AGENT_DESKTOP_VERSION}).",
    )
    parser.add_argument(
        "--target-dir",
        default=None,
        help="Destination directory (default: <runtime_dir>/data/bin).",
    )
    parser.add_argument(
        "--os",
        dest="system",
        default=None,
        help="Override target OS (windows, linux, darwin).",
    )
    parser.add_argument(
        "--arch",
        dest="machine",
        default=None,
        help="Override target CPU architecture (x86_64, arm64).",
    )
    parser.add_argument(
        "--base-url",
        default=RELEASE_BASE_URL,
        help="Release download base URL.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        result = install_agent_desktop(
            version=args.version,
            target_dir=args.target_dir,
            system=args.system,
            machine=args.machine,
            base_url=args.base_url,
        )
    except InstallerError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "status": "installed",
                "binary_path": str(result.binary_path),
                "version": result.version,
                "asset_name": result.asset_name,
                "sha256": result.sha256,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

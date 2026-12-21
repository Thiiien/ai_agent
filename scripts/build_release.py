"""Build sourceless Aegis Home Node release bundles."""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY_HOME_NODE_DIR = REPO_ROOT / "deploy" / "home-node"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "dist" / "releases"
DEFAULT_REGISTRY = "ghcr.io/thiiien"
DEFAULT_TAG = "latest"

_FORBIDDEN_DIRS = frozenset(
    {".git", "data", "__pycache__", ".venv", ".scratch", "tests", ".pytest_cache"}
)
_FORBIDDEN_SUFFIXES = frozenset({".py", ".pyc", ".pyo", ".pyd", ".pem", ".key"})
_FORBIDDEN_NAMES = frozenset(
    {"dockerfile", "docker-compose.build.yml", "pyproject.toml", "id_rsa", "id_ed25519"}
)
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def read_project_version(repo_root: Path = REPO_ROOT) -> str:
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    version = str(pyproject.get("project", {}).get("version", "")).strip()
    if not version:
        raise ValueError("Missing [project].version in pyproject.toml")
    return version


def validate_version(version: str) -> str:
    cleaned = version.strip()
    if not _SAFE_VERSION_RE.match(cleaned) or ".." in cleaned:
        raise ValueError(f"Invalid release version: {version!r}")
    return cleaned


def validate_archive_entry(rel_path: str) -> str:
    """Reject source trees, build definitions, git metadata, runtime data, or secret files."""
    norm = rel_path.replace("\\", "/").strip()
    if not norm or norm.startswith("/") or norm.endswith("/"):
        raise ValueError(f"Invalid archive entry path: {rel_path!r}")
    parts = norm.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Unsafe relative path in release archive: {rel_path!r}")

    lower_parts = [part.lower() for part in parts]
    for bad_dir in _FORBIDDEN_DIRS:
        if bad_dir in lower_parts:
            raise ValueError(f"Forbidden directory '{bad_dir}' in release archive: {norm}")

    name = parts[-1]
    lower_name = name.lower()
    if lower_name in _FORBIDDEN_NAMES:
        raise ValueError(f"Forbidden file '{name}' in release archive: {norm}")

    suffix = Path(name).suffix.lower()
    if suffix in _FORBIDDEN_SUFFIXES:
        raise ValueError(f"Forbidden file extension '{suffix}' in release archive: {norm}")

    if (lower_name == ".env" or lower_name.startswith(".env.")) and not lower_name.endswith(".example"):
        raise ValueError(f"Forbidden environment/secret file '{name}' in release archive: {norm}")

    return norm


def _render_env_template(template_text: str, *, registry: str, tag: str) -> str:
    lines: list[str] = []
    seen_registry = False
    seen_tag = False
    for line in template_text.splitlines():
        if line.startswith("AEGIS_IMAGE_REGISTRY="):
            lines.append(f"AEGIS_IMAGE_REGISTRY={registry}")
            seen_registry = True
        elif line.startswith("AEGIS_IMAGE_TAG="):
            lines.append(f"AEGIS_IMAGE_TAG={tag}")
            seen_tag = True
        else:
            lines.append(line)
    if not seen_registry:
        lines.append(f"AEGIS_IMAGE_REGISTRY={registry}")
    if not seen_tag:
        lines.append(f"AEGIS_IMAGE_TAG={tag}")
    return "\n".join(lines) + "\n"


def _write_validated_zip(
    zip_path: Path,
    root_prefix: str,
    files: list[tuple[str, bytes]],
    *,
    executable_paths: frozenset[str] = frozenset(),
) -> Path:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = zip_path.with_suffix(".zip.tmp")
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel_path, content in files:
                safe_rel = validate_archive_entry(rel_path)
                arcname = f"{root_prefix}/{safe_rel}"
                if safe_rel in executable_paths:
                    if b"\r" in content:
                        raise ValueError(f"Executable script must use LF-only line endings: {safe_rel}")
                    info = zipfile.ZipInfo(arcname)
                    info.create_system = 3  # Unix so Linux unzip honors POSIX mode bits
                    info.external_attr = (0o100755 & 0xFFFF) << 16
                    info.compress_type = zipfile.ZIP_DEFLATED
                    zf.writestr(info, content)
                else:
                    zf.writestr(arcname, content)
        tmp_zip.replace(zip_path)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise
    return zip_path


def _export_linux_images(
    *,
    output_dir: Path,
    bundle_name: str,
    registry: str,
    tag: str,
) -> Path:
    docker_cli = shutil.which("docker")
    if not docker_cli:
        raise RuntimeError("Docker CLI not found on PATH; cannot run --export-images")

    compose_file = DEPLOY_HOME_NODE_DIR / "docker-compose.yml"
    build_overlay = DEPLOY_HOME_NODE_DIR / "docker-compose.build.yml"
    runtime_image = f"{registry}/aegis-home-node-runtime:{tag}"
    voice_image = f"{registry}/aegis-home-node-voice:{tag}"
    tar_path = output_dir / f"{bundle_name}-images.tar"

    env = dict(os.environ)
    env["AEGIS_IMAGE_REGISTRY"] = registry
    env["AEGIS_IMAGE_TAG"] = tag

    subprocess.run(
        [
            docker_cli,
            "compose",
            "-f",
            str(compose_file),
            "-f",
            str(build_overlay),
            "build",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        check=True,
    )
    subprocess.run(
        [docker_cli, "save", "-o", str(tar_path), runtime_image, voice_image],
        cwd=str(REPO_ROOT),
        env=env,
        check=True,
    )
    return tar_path


def build_linux_release(args: argparse.Namespace) -> list[Path]:
    explicit_version = args.version is not None
    version = validate_version(args.version if explicit_version else read_project_version())
    registry = (DEFAULT_REGISTRY if args.registry is None else args.registry).strip().rstrip("/")
    if args.tag is not None:
        tag = args.tag.strip()
    elif explicit_version:
        tag = version
    else:
        tag = DEFAULT_TAG
    if not registry or any(ch.isspace() for ch in registry):
        raise ValueError(f"Invalid container image registry: {args.registry!r}")
    if not tag or any(ch.isspace() for ch in tag):
        raise ValueError(f"Invalid container image tag: {args.tag!r}")
    output_dir = Path(args.output_dir).resolve()
    bundle_name = f"aegis-home-node-linux-{version}"

    asset_sources: list[tuple[str, Path]] = [
        ("docker-compose.yml", DEPLOY_HOME_NODE_DIR / "docker-compose.yml"),
        ("docker-compose.audio.yml", DEPLOY_HOME_NODE_DIR / "docker-compose.audio.yml"),
        (".env.home-node.example", DEPLOY_HOME_NODE_DIR / ".env.home-node.example"),
        ("searxng/settings.yml", DEPLOY_HOME_NODE_DIR / "searxng" / "settings.yml"),
        ("Modelfile.ai-agent", REPO_ROOT / "Modelfile.ai-agent"),
        ("systemd/aegis-home-node.service", DEPLOY_HOME_NODE_DIR / "systemd" / "aegis-home-node.service"),
        ("README.md", DEPLOY_HOME_NODE_DIR / "README.md"),
        ("deploy.sh", DEPLOY_HOME_NODE_DIR / "deploy.sh"),
    ]

    entries: list[tuple[str, bytes]] = []
    for rel_path, src_path in asset_sources:
        if not src_path.is_file():
            raise FileNotFoundError(f"Required release asset missing: {src_path}")
        if rel_path == ".env.home-node.example":
            rendered = _render_env_template(
                src_path.read_text(encoding="utf-8"),
                registry=registry,
                tag=tag,
            )
            entries.append((rel_path, rendered.encode("utf-8")))
        else:
            entries.append((rel_path, src_path.read_bytes()))

    zip_path = _write_validated_zip(
        output_dir / f"{bundle_name}.zip",
        bundle_name,
        entries,
        executable_paths=frozenset({"deploy.sh"}),
    )
    artifacts = [zip_path]

    if args.export_images:
        tar_path = _export_linux_images(
            output_dir=output_dir,
            bundle_name=bundle_name,
            registry=registry,
            tag=tag,
        )
        artifacts.append(tar_path)

    return artifacts


def _build_python_wheel(repo_root: Path, wheel_dir: Path) -> Path:
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "wheel",
        "--no-deps",
        "--wheel-dir",
        str(wheel_dir),
    ]
    if importlib.util.find_spec("setuptools") is not None:
        cmd.append("--no-build-isolation")
    cmd.append(str(repo_root))

    transient_dirs = [repo_root / "build", repo_root / "ai_agent.egg-info"]
    preexisting = {path for path in transient_dirs if path.exists()}
    try:
        subprocess.run(cmd, cwd=str(repo_root), check=True)
    finally:
        for path in transient_dirs:
            if path not in preexisting and path.exists():
                shutil.rmtree(path, ignore_errors=True)

    wheels = sorted(wheel_dir.glob("*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(f"Expected exactly 1 built wheel in {wheel_dir}, found: {[w.name for w in wheels]}")
    return wheels[0]


def _collect_directory_entries(base_dir: Path, rel_root: str) -> list[tuple[str, bytes]]:
    if not base_dir.is_dir():
        raise FileNotFoundError(f"Required release asset directory missing: {base_dir}")
    collected: list[tuple[str, bytes]] = []
    for path in sorted(base_dir.rglob("*")):
        if path.is_file():
            rel = f"{rel_root}/{path.relative_to(base_dir).as_posix()}"
            collected.append((rel, path.read_bytes()))
    if not collected:
        raise FileNotFoundError(f"Required release asset directory is empty: {base_dir}")
    return collected


def build_windows_release(args: argparse.Namespace) -> list[Path]:
    version = validate_version(args.version if args.version is not None else read_project_version())
    output_dir = Path(args.output_dir).resolve()
    bundle_name = f"aegis-home-node-windows-{version}"

    entries: list[tuple[str, bytes]] = []
    with tempfile.TemporaryDirectory(prefix="aegis-wheel-") as tmp_dir:
        wheel_path = _build_python_wheel(REPO_ROOT, Path(tmp_dir))
        entries.append((f"dist/{wheel_path.name}", wheel_path.read_bytes()))

    entries.extend(_collect_directory_entries(REPO_ROOT / "ui", "ui"))
    entries.extend(_collect_directory_entries(REPO_ROOT / "prompts", "prompts"))

    fixed_sources: list[tuple[str, Path]] = [
        ("deploy.cmd", REPO_ROOT / "deploy.cmd"),
        ("scripts/deploy_windows.ps1", REPO_ROOT / "scripts" / "deploy_windows.ps1"),
        ("scripts/run_local.cmd", REPO_ROOT / "scripts" / "run_local.cmd"),
        ("scripts/run_local.ps1", REPO_ROOT / "scripts" / "run_local.ps1"),
        (".env.example", REPO_ROOT / ".env.example"),
        ("Modelfile.ai-agent", REPO_ROOT / "Modelfile.ai-agent"),
        ("deploy/home-node/searxng/settings.yml", DEPLOY_HOME_NODE_DIR / "searxng" / "settings.yml"),
    ]
    for rel_path, src_path in fixed_sources:
        if not src_path.is_file():
            raise FileNotFoundError(f"Required release asset missing: {src_path}")
        entries.append((rel_path, src_path.read_bytes()))

    zip_path = _write_validated_zip(output_dir / f"{bundle_name}.zip", bundle_name, entries)
    return [zip_path]


def build_all_releases(args: argparse.Namespace) -> list[Path]:
    return build_linux_release(args) + build_windows_release(args)


BUILDERS: dict[str, Callable[[argparse.Namespace], list[Path]]] = {
    "all": build_all_releases,
    "linux": build_linux_release,
    "windows": build_windows_release,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build sourceless Aegis Home Node release bundles.",
    )
    parser.add_argument(
        "--target",
        required=True,
        choices=sorted(BUILDERS.keys()),
        help="Release bundle target platform.",
    )
    parser.add_argument(
        "--version",
        default=None,
        help="Release version string (defaults to [project].version in pyproject.toml).",
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Output directory for generated release archives (default: dist/releases).",
    )
    parser.add_argument(
        "--registry",
        default=DEFAULT_REGISTRY,
        help=f"Container image registry prefix for Linux bundles (default: {DEFAULT_REGISTRY}).",
    )
    parser.add_argument(
        "--tag",
        default=None,
        help=f"Container image tag for Linux bundles (defaults to --version when provided, otherwise {DEFAULT_TAG}).",
    )
    parser.add_argument(
        "--export-images",
        action="store_true",
        help="Build and docker-save runtime and voice-station images to an offline .tar archive beside the Linux bundle.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    artifacts = BUILDERS[args.target](args)
    for artifact in artifacts:
        print(artifact)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

from __future__ import annotations

import hashlib
import hmac
import io
import os
import platform
import re
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import httpx

from app.core.config import resolve_runtime_dir
from app.core.llm_client import should_trust_proxy_env

DEFAULT_AGENT_DESKTOP_VERSION = "v1.4.1"
RELEASE_BASE_URL = "https://github.com/vercel-labs/agent-desktop/releases/download"
_VERSION_RE = re.compile(r"^v?[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_MAX_ARCHIVE_BYTES = 256 * 1024 * 1024

_TARGET_TRIPLE_MAP: dict[tuple[str, str], tuple[str, str]] = {
    ("windows", "x86_64"): ("x86_64-pc-windows-msvc", "agent-desktop.exe"),
    ("windows", "arm64"): ("aarch64-pc-windows-msvc", "agent-desktop.exe"),
    ("linux", "x86_64"): ("x86_64-unknown-linux-gnu", "agent-desktop"),
    ("linux", "arm64"): ("aarch64-unknown-linux-gnu", "agent-desktop"),
    ("darwin", "arm64"): ("aarch64-apple-darwin", "agent-desktop"),
    ("darwin", "x86_64"): ("x86_64-apple-darwin", "agent-desktop"),
}


class InstallerError(RuntimeError):
    """Raised when downloading, verifying, or extracting agent-desktop fails."""


@dataclass(frozen=True, slots=True)
class InstallResult:
    binary_path: Path
    version: str
    asset_name: str
    sha256: str


def _normalize_os(system: str | None) -> str:
    raw = (system if system is not None else platform.system()).strip().lower()
    if raw in {"windows", "win32", "win"}:
        return "windows"
    if raw in {"darwin", "macos", "osx"}:
        return "darwin"
    if raw == "linux":
        return "linux"
    raise InstallerError(f"Unsupported operating system: '{raw or system}'.")


def _normalize_arch(machine: str | None) -> str:
    raw = (machine if machine is not None else platform.machine()).strip().lower()
    if raw in {"x86_64", "amd64", "x64"}:
        return "x86_64"
    if raw in {"arm64", "aarch64"}:
        return "arm64"
    raise InstallerError(f"Unsupported CPU architecture: '{raw or machine}'.")


def _validate_version(version: str) -> str:
    clean = str(version or "").strip()
    if not _VERSION_RE.fullmatch(clean):
        raise InstallerError(f"Invalid agent-desktop version '{version}'.")
    return clean


def resolve_release_asset(
    *,
    version: str = DEFAULT_AGENT_DESKTOP_VERSION,
    system: str | None = None,
    machine: str | None = None,
) -> tuple[str, str]:
    """Return (archive_asset_name, executable_filename) for the given OS/arch and release version."""
    clean_version = _validate_version(version)
    os_key = _normalize_os(system)
    arch_key = _normalize_arch(machine)
    spec = _TARGET_TRIPLE_MAP.get((os_key, arch_key))
    if spec is None:
        raise InstallerError(f"No official agent-desktop release for {os_key}/{arch_key}.")
    triple, binary_name = spec
    return f"agent-desktop-{clean_version}-{triple}.tar.gz", binary_name


def parse_checksums(checksums_text: str, asset_name: str) -> str:
    """Extract the exact lowercase SHA-256 hex digest for asset_name from checksums.txt."""
    for raw_line in checksums_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, raw_name = parts[0].strip(), parts[1].strip()
        if raw_name.startswith("*"):
            raw_name = raw_name[1:]
        if raw_name.startswith("./"):
            raw_name = raw_name[2:]
        if raw_name == asset_name:
            if not _SHA256_RE.fullmatch(digest):
                raise InstallerError(f"Malformed SHA-256 digest for '{asset_name}' in checksums.txt.")
            return digest.lower()
    raise InstallerError(f"Asset '{asset_name}' not found in release checksums.txt.")


def _validate_member_safety(member: tarfile.TarInfo) -> None:
    name = member.name
    if not name or "\x00" in name:
        raise InstallerError(f"Unsafe archive member name: {name!r}")
    if member.issym() or member.islnk():
        raise InstallerError(f"Refusing archive containing link member '{name}'.")
    if member.ischr() or member.isblk() or member.isfifo():
        raise InstallerError(f"Refusing archive containing special device member '{name}'.")
    if name.startswith(("/", "\\")) or "\\" in name:
        raise InstallerError(f"Refusing archive member with unsafe path '{name}'.")
    parts = PurePosixPath(name).parts
    if not parts or any(part in {"..", ""} for part in parts):
        raise InstallerError(f"Refusing archive member with path traversal '{name}'.")
    if ":" in parts[0]:
        raise InstallerError(f"Refusing archive member with drive prefix '{name}'.")


def _extract_binary_bytes(archive_bytes: bytes, *, expected_binary_name: str) -> bytes:
    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
            members = tf.getmembers()
            matches: list[tarfile.TarInfo] = []
            for member in members:
                _validate_member_safety(member)
                if member.isreg() and PurePosixPath(member.name).name == expected_binary_name:
                    matches.append(member)
            if not matches:
                raise InstallerError(
                    f"Archive does not contain expected executable '{expected_binary_name}'."
                )
            if len(matches) > 1:
                raise InstallerError(
                    f"Archive contains multiple '{expected_binary_name}' entries; refusing ambiguous extraction."
                )
            extracted = tf.extractfile(matches[0])
            if extracted is None:
                raise InstallerError(f"Failed to read '{expected_binary_name}' from archive.")
            data = extracted.read()
            if not data:
                raise InstallerError(f"Extracted '{expected_binary_name}' is empty.")
            return data
    except (tarfile.TarError, EOFError, OSError) as exc:
        if isinstance(exc, InstallerError):
            raise
        raise InstallerError(f"Invalid or corrupted .tar.gz archive: {exc}") from exc


def _write_executable_atomic(dest_path: Path, data: bytes) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest_path.parent,
            prefix=f".{dest_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name != "nt":
            os.chmod(tmp_path, 0o755)
        os.replace(tmp_path, dest_path)
    except Exception:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def default_install_dir(runtime_dir: str | Path | None = None) -> Path:
    return resolve_runtime_dir("data/bin", configured_root=runtime_dir)


def install_agent_desktop(
    *,
    version: str = DEFAULT_AGENT_DESKTOP_VERSION,
    target_dir: str | Path | None = None,
    system: str | None = None,
    machine: str | None = None,
    base_url: str = RELEASE_BASE_URL,
    timeout_seconds: float = 60.0,
    transport: httpx.BaseTransport | None = None,
) -> InstallResult:
    """Download, SHA-256 verify, and safely extract the pinned official agent-desktop binary."""
    clean_version = _validate_version(version)
    asset_name, binary_name = resolve_release_asset(
        version=clean_version,
        system=system,
        machine=machine,
    )
    root = str(base_url or RELEASE_BASE_URL).strip().rstrip("/")
    if not root.startswith(("https://", "http://")):
        raise InstallerError(f"Invalid release base URL '{base_url}'.")

    checksums_url = f"{root}/{clean_version}/checksums.txt"
    archive_url = f"{root}/{clean_version}/{asset_name}"
    trust_env = False if transport is not None else should_trust_proxy_env(checksums_url)

    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=httpx.Timeout(timeout_seconds),
            trust_env=trust_env,
            transport=transport,
        ) as client:
            checksums_resp = client.get(checksums_url)
            checksums_resp.raise_for_status()
            expected_sha256 = parse_checksums(checksums_resp.text, asset_name)

            archive_resp = client.get(archive_url)
            archive_resp.raise_for_status()
            archive_bytes = archive_resp.content
    except httpx.HTTPError as exc:
        raise InstallerError(f"Failed to download agent-desktop release: {exc}") from exc

    if len(archive_bytes) > _MAX_ARCHIVE_BYTES:
        raise InstallerError(
            f"Downloaded archive exceeds maximum allowed size ({_MAX_ARCHIVE_BYTES} bytes)."
        )

    actual_sha256 = hashlib.sha256(archive_bytes).hexdigest().lower()
    if not hmac.compare_digest(actual_sha256, expected_sha256):
        raise InstallerError(
            f"SHA-256 checksum mismatch for '{asset_name}': "
            f"expected {expected_sha256[:16]}..., got {actual_sha256[:16]}..."
        )

    binary_bytes = _extract_binary_bytes(archive_bytes, expected_binary_name=binary_name)
    dest_dir = Path(target_dir).expanduser().resolve() if target_dir is not None else default_install_dir()
    dest_path = dest_dir / binary_name
    _write_executable_atomic(dest_path, binary_bytes)

    return InstallResult(
        binary_path=dest_path,
        version=clean_version,
        asset_name=asset_name,
        sha256=actual_sha256,
    )

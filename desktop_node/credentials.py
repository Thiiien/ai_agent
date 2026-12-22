from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from app.connectors.vault import CredentialVault, VaultError, _apply_owner_only_permissions

_CRED_FORMAT = "aegis-desktop-node-cred-v1"


class CredentialStoreError(RuntimeError):
    """Raised when encrypted Desktop Node credentials cannot be read or validated."""


@dataclass(frozen=True, slots=True)
class DesktopNodeCredentials:
    server_url: str
    node_id: str
    node_token: str
    name: str = ""


def default_credentials_path() -> Path:
    return Path.home() / ".aegis" / "desktop_node.json"


def _key_path_for(cred_path: Path) -> Path:
    if cred_path.suffix == ".key":
        return cred_path.parent / f"{cred_path.name}.key"
    return cred_path.with_suffix(".key")


def _apply_owner_only_dir(directory: Path) -> None:
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass


def _ensure_parent_dir(parent: Path) -> None:
    created = not parent.exists()
    parent.mkdir(parents=True, exist_ok=True)
    if created or parent.resolve() == default_credentials_path().parent.resolve():
        _apply_owner_only_dir(parent)


def _write_owner_only_atomic(dest_path: Path, data: bytes) -> None:
    _ensure_parent_dir(dest_path.parent)
    tmp_path = dest_path.parent / f".{dest_path.name}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(tmp_path), flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _apply_owner_only_permissions(tmp_path)
        os.replace(tmp_path, dest_path)
        _apply_owner_only_permissions(dest_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def save_credentials(path: Path | str, creds: DesktopNodeCredentials) -> Path:
    cred_path = Path(path).expanduser()
    server_url = str(creds.server_url or "").strip().rstrip("/")
    node_id = str(creds.node_id or "").strip()
    node_token = str(creds.node_token or "").strip()
    name = str(creds.name or "").strip()
    if not server_url.startswith(("http://", "https://")):
        raise CredentialStoreError("server_url must start with http:// or https://")
    if not node_id or not node_token:
        raise CredentialStoreError("node_id and node_token must be non-empty")

    _ensure_parent_dir(cred_path.parent)
    vault = CredentialVault(_key_path_for(cred_path))
    ciphertext = vault.encrypt_json(
        {
            "server_url": server_url,
            "node_id": node_id,
            "node_token": node_token,
            "name": name,
        }
    )
    envelope = json.dumps(
        {"format": _CRED_FORMAT, "ciphertext": ciphertext},
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8") + b"\n"
    _write_owner_only_atomic(cred_path, envelope)
    return cred_path


def load_credentials(path: Path | str) -> DesktopNodeCredentials | None:
    cred_path = Path(path).expanduser()
    if not cred_path.is_file():
        return None
    key_path = _key_path_for(cred_path)
    if not key_path.is_file():
        raise CredentialStoreError(
            f"Missing encryption key '{key_path}' for Desktop Node credentials."
        )
    try:
        raw = json.loads(cred_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CredentialStoreError(f"Failed to read Desktop Node credentials: {exc}") from exc

    if not isinstance(raw, dict) or raw.get("format") != _CRED_FORMAT:
        raise CredentialStoreError("Unrecognized Desktop Node credential file format.")
    ciphertext = raw.get("ciphertext")
    if not isinstance(ciphertext, str) or not ciphertext:
        raise CredentialStoreError("Missing encrypted payload in Desktop Node credential file.")

    vault = CredentialVault(key_path)
    try:
        payload = vault.decrypt_json(ciphertext)
    except VaultError as exc:
        raise CredentialStoreError(f"Failed to decrypt Desktop Node credentials: {exc}") from exc

    server_url = str(payload.get("server_url") or "").strip().rstrip("/")
    node_id = str(payload.get("node_id") or "").strip()
    node_token = str(payload.get("node_token") or "").strip()
    name = str(payload.get("name") or "").strip()
    if not server_url or not node_id or not node_token:
        raise CredentialStoreError("Decrypted Desktop Node credentials are incomplete.")
    return DesktopNodeCredentials(
        server_url=server_url,
        node_id=node_id,
        node_token=node_token,
        name=name,
    )


def clear_credentials(path: Path | str) -> bool:
    cred_path = Path(path).expanduser()
    existed = cred_path.is_file()
    for target in (cred_path, _key_path_for(cred_path)):
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
    return existed

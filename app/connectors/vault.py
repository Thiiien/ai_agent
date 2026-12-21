from __future__ import annotations

import base64
import binascii
import json
import os
import secrets
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from nacl.exceptions import CryptoError
from nacl.secret import SecretBox
from nacl.utils import random as nacl_random

VAULT_KEY_SIZE = SecretBox.KEY_SIZE  # 32 bytes for XSalsa20-Poly1305
CIPHERTEXT_PREFIX = "nacl1:"


class VaultError(Exception):
    """Raised when vault key material or authenticated ciphertext is invalid or tampered."""


def _encode_key_text(raw_key: bytes) -> str:
    return base64.urlsafe_b64encode(raw_key).decode("ascii").rstrip("=")


def _decode_key_bytes(raw_bytes: bytes) -> bytes:
    if len(raw_bytes) == VAULT_KEY_SIZE:
        return raw_bytes
    try:
        text = raw_bytes.decode("ascii").strip()
        if not text:
            raise VaultError("Connector vault key file is empty")
        pad = "=" * ((-len(text)) % 4)
        decoded = base64.urlsafe_b64decode(text + pad)
    except (UnicodeDecodeError, binascii.Error, ValueError) as exc:
        raise VaultError("Connector vault key file is malformed") from exc
    if len(decoded) != VAULT_KEY_SIZE:
        raise VaultError(
            f"Invalid connector vault key length: expected {VAULT_KEY_SIZE} bytes, got {len(decoded)}"
        )
    return decoded


def _apply_owner_only_permissions(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        # Windows POSIX chmod only adjusts read-only bits; best-effort without breaking local dev.
        pass


def _write_key_file_atomic(key_path: Path, raw_key: bytes) -> None:
    key_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (_encode_key_text(raw_key) + "\n").encode("ascii")
    tmp_path = key_path.parent / f".{key_path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(tmp_path), flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        _apply_owner_only_permissions(tmp_path)
        os.replace(tmp_path, key_path)
        _apply_owner_only_permissions(key_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class CredentialVault:
    """Authenticated encryption vault (XSalsa20-Poly1305) backed by an owner-only local key file."""

    def __init__(self, key_path: Path) -> None:
        self.key_path = Path(key_path)
        self._lock = threading.Lock()
        self._box: SecretBox | None = None

    def _ensure_box(self) -> SecretBox:
        if self._box is not None:
            return self._box
        with self._lock:
            if self._box is not None:
                return self._box
            if self.key_path.is_file():
                raw_key = _decode_key_bytes(self.key_path.read_bytes())
                _apply_owner_only_permissions(self.key_path)
            else:
                raw_key = nacl_random(VAULT_KEY_SIZE)
                _write_key_file_atomic(self.key_path, raw_key)
            self._box = SecretBox(raw_key)
            return self._box

    def ensure_key(self) -> Path:
        self._ensure_box()
        return self.key_path

    def encrypt_json(self, payload: Mapping[str, Any]) -> str:
        box = self._ensure_box()
        plaintext = json.dumps(
            dict(payload),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        encrypted = bytes(box.encrypt(plaintext))
        return CIPHERTEXT_PREFIX + base64.urlsafe_b64encode(encrypted).decode("ascii")

    def decrypt_json(self, ciphertext: str) -> dict[str, Any]:
        if not isinstance(ciphertext, str) or not ciphertext.startswith(CIPHERTEXT_PREFIX):
            raise VaultError("Invalid ciphertext format")
        encoded = ciphertext[len(CIPHERTEXT_PREFIX) :]
        if not encoded:
            raise VaultError("Empty ciphertext payload")
        box = self._ensure_box()
        try:
            raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
            plaintext = box.decrypt(raw)
            parsed = json.loads(plaintext.decode("utf-8"))
        except (CryptoError, UnicodeError, binascii.Error, ValueError, TypeError) as exc:
            raise VaultError("Failed to authenticate or decrypt connector credentials") from exc
        if not isinstance(parsed, dict):
            raise VaultError("Decrypted connector payload must be a JSON object")
        return parsed

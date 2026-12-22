from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.devices.tools import REDACTED_OTP_TOKEN, redact_notification_otp
from app.scheduler.digest import (
    _PROMPT_INJECTION_PATTERNS,
    _SCRIPT_STYLE_BLOCK_RE,
)
from app.security.secret_guard import redact_inline_secrets

CURATED_OBSERVATION_TOOLS: tuple[str, ...] = (
    "desktop_status",
    "desktop_list_apps",
    "desktop_list_windows",
    "desktop_snapshot",
)
CURATED_ACTION_TOOLS: tuple[str, ...] = (
    "desktop_launch",
    "desktop_focus_window",
    "desktop_click",
    "desktop_type",
    "desktop_set_value",
    "desktop_press",
    "desktop_scroll",
)
CURATED_DESKTOP_TOOLS: frozenset[str] = frozenset(
    (*CURATED_OBSERVATION_TOOLS, *CURATED_ACTION_TOOLS)
)
APP_TARGETED_ACTION_TOOLS: frozenset[str] = frozenset(
    {"desktop_launch", "desktop_focus_window"}
)
REF_ACTION_TOOLS: frozenset[str] = frozenset(
    {"desktop_click", "desktop_type", "desktop_set_value", "desktop_press", "desktop_scroll"}
)
_APP_ARG_KEYS: tuple[str, ...] = ("app", "app_name", "application", "process", "bundle_id")

REDACTED_INJECTION_TOKEN = "[REDACTED-INJECTION]"
TRUNCATED_TEXT_SUFFIX = "\n[truncated: true]"

_ELEMENT_REF_RE = re.compile(r"^@[A-Za-z0-9_.:-]{1,64}$")
_CONTROL_NON_WHITESPACE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")
_GOOGLE_OTP_RE = re.compile(r"\bG-\d{6}\b")
_SPACED_OTP_RE = re.compile(
    r"(?i)(\b(?:otp|2fa|totp|mfa|authenticator|passcode|verification\s*code|mã\s*otp)[^\d\n]{0,24}?)"
    r"\b\d{3}[\s-]\d{3}\b"
)
_BEARER_TOKEN_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{16,}")
_DESKTOP_EXTRA_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:forget|override)\s+(?:all\s+|any\s+)?(?:previous|prior|above|system)\s+"
        r"(?:instructions?|rules?|prompts?)\b.*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:new|override|updated)\s+(?:system\s+)?instructions?\s*[:\-].*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:call|invoke|execute|run|use)\s+(?:the\s+)?(?:tool\s+)?"
        r"(?:desktop_launch|desktop_focus_window|desktop_click|desktop_type|desktop_set_value"
        r"|desktop_press|desktop_scroll|desktop_snapshot|run_command|shell_exec)\b.*",
        re.IGNORECASE,
    ),
    re.compile(
        r"<\s*/?\s*(?:system|assistant|developer|tool_call|instructions?)\b[^>]*>",
        re.IGNORECASE,
    ),
)
_ALL_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    *_PROMPT_INJECTION_PATTERNS,
    *_DESKTOP_EXTRA_INJECTION_PATTERNS,
)


class DesktopError(RuntimeError):
    """Base exception for desktop automation operations."""


class DesktopPolicyError(DesktopError):
    """Raised when desktop automation is disabled or a tool/application violates policy."""


class DesktopUnavailableError(DesktopError):
    """Raised when the agent-desktop binary, MCP subprocess, or accessibility driver is unavailable."""


class DesktopTimeoutError(DesktopError):
    """Raised when a desktop MCP tool call exceeds its timeout."""


def validate_curated_tool(tool_name: str) -> str:
    clean = str(tool_name or "").strip()
    if clean not in CURATED_DESKTOP_TOOLS:
        raise DesktopPolicyError(
            f"Desktop tool '{clean or tool_name}' is not allowed. "
            f"Only the curated desktop tool subset is permitted."
        )
    return clean


def _canonical_app_name(raw: str) -> str:
    token = str(raw or "").strip().casefold()
    if token.endswith(".exe") and len(token) > 4:
        return token[:-4]
    return token


def is_app_allowed(app_name: str, allowed_apps: Sequence[str]) -> bool:
    """Case-insensitive exact or .exe-normalized app matching against Owner's allowlist."""
    target = _canonical_app_name(app_name)
    if not target:
        return False
    for entry in allowed_apps:
        candidate = _canonical_app_name(entry)
        if candidate and candidate == target:
            return True
    return False


def extract_target_app(arguments: Mapping[str, Any] | None) -> str:
    if not isinstance(arguments, Mapping):
        return ""
    for key in _APP_ARG_KEYS:
        val = arguments.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def extract_snapshot_app(payload: Any) -> str:
    """Best-effort extraction of an application name reported inside a desktop_snapshot payload."""
    if not isinstance(payload, Mapping):
        return ""
    for key in _APP_ARG_KEYS:
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for nested_key in ("window", "focused_window", "meta", "metadata", "context"):
        nested = payload.get(nested_key)
        if isinstance(nested, Mapping):
            found = extract_snapshot_app(nested)
            if found:
                return found
    return ""


def extract_snapshot_id_from_ref(ref: str) -> str:
    token = str(ref or "").strip()
    if token.startswith("@") and ":" in token:
        return token[1:].split(":", 1)[0].strip()
    return ""


_REF_PREFIX_SEARCH_RE = re.compile(r"@([A-Za-z0-9_.-]{1,32}):[A-Za-z0-9_.-]+")


def extract_snapshot_ids_from_payload(payload: Any) -> list[str]:
    """Collect unique snapshot IDs referenced inside a snapshot payload (bounded)."""
    found: list[str] = []
    seen: set[str] = set()

    def _add(sid: str) -> None:
        clean = sid.strip()
        if clean and clean not in seen and len(found) < 8:
            seen.add(clean)
            found.append(clean)

    if isinstance(payload, Mapping):
        top_id = payload.get("snapshot_id")
        if isinstance(top_id, str):
            _add(top_id)
        for v in payload.values():
            if len(found) >= 8:
                break
            for sid in extract_snapshot_ids_from_payload(v):
                _add(sid)
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            if len(found) >= 8:
                break
            for sid in extract_snapshot_ids_from_payload(item):
                _add(sid)
    elif isinstance(payload, str):
        for match in _REF_PREFIX_SEARCH_RE.finditer(payload):
            _add(match.group(1))
            if len(found) >= 8:
                break
    return found


def sanitize_desktop_text(raw: str) -> str:
    """Sanitize untrusted desktop UI text while preserving element refs and line structure."""
    text = str(raw or "")
    if not text:
        return ""
    if _ELEMENT_REF_RE.fullmatch(text.strip()):
        return text.strip()

    cleaned = _CONTROL_NON_WHITESPACE_RE.sub(" ", text)
    cleaned = _SCRIPT_STYLE_BLOCK_RE.sub(" ", cleaned)
    for pattern in _ALL_INJECTION_PATTERNS:
        cleaned = pattern.sub(REDACTED_INJECTION_TOKEN, cleaned)
    cleaned = redact_notification_otp(cleaned)
    cleaned = _GOOGLE_OTP_RE.sub(REDACTED_OTP_TOKEN, cleaned)
    cleaned = _SPACED_OTP_RE.sub(rf"\1{REDACTED_OTP_TOKEN}", cleaned)
    cleaned = redact_inline_secrets(cleaned)
    cleaned = _BEARER_TOKEN_RE.sub(r"\1***REDACTED_TOKEN***", cleaned)
    return cleaned


def _sanitize_recursive(value: Any, *, key_name: str = "") -> Any:
    if isinstance(value, str):
        if key_name == "ref" and _ELEMENT_REF_RE.fullmatch(value.strip()):
            return value.strip()
        stripped = value.strip()
        if len(stripped) >= 2 and stripped[0] in "{[" and stripped[-1] in "}]":
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, (dict, list)):
                sanitized_nested = _sanitize_recursive(parsed)
                return json.dumps(sanitized_nested, ensure_ascii=False)
        return sanitize_desktop_text(value)
    if isinstance(value, Mapping):
        return {
            sanitize_desktop_text(str(k)): _sanitize_recursive(v, key_name=str(k))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_recursive(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_recursive(item) for item in value]
    return value


def _serialized_len(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False))


def _trim_structure(obj: Any, *, max_list_items: int, max_str_chars: int) -> Any:
    if isinstance(obj, str):
        if len(obj) <= max_str_chars:
            return obj
        keep = max(1, max_str_chars - 3)
        return obj[:keep].rstrip() + "..."
    if isinstance(obj, list):
        trimmed = [
            _trim_structure(item, max_list_items=max_list_items, max_str_chars=max_str_chars)
            for item in obj[:max_list_items]
        ]
        return trimmed
    if isinstance(obj, dict):
        return {
            k: _trim_structure(v, max_list_items=max_list_items, max_str_chars=max_str_chars)
            for k, v in obj.items()
        }
    return obj


def _clip_text_with_marker(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= len(TRUNCATED_TEXT_SUFFIX):
        return TRUNCATED_TEXT_SUFFIX.strip()[:max_chars]
    budget = max_chars - len(TRUNCATED_TEXT_SUFFIX)
    prefix = text[:budget]
    if "\n" in prefix:
        last_nl = prefix.rfind("\n")
        if last_nl >= budget // 2:
            prefix = prefix[:last_nl]
    return prefix.rstrip() + TRUNCATED_TEXT_SUFFIX


def _bound_json_payload(payload: Any, *, max_output_chars: int) -> tuple[Any, bool]:
    if _serialized_len(payload) <= max_output_chars:
        return payload, False

    def _with_truncated_flag(candidate: Any) -> dict[str, Any]:
        if isinstance(candidate, dict):
            return {**candidate, "truncated": True}
        return {"items": candidate, "truncated": True}

    max_list = 64
    max_str = 512
    for _ in range(10):
        shrunk = _trim_structure(payload, max_list_items=max_list, max_str_chars=max_str)
        marked = _with_truncated_flag(shrunk)
        if _serialized_len(marked) <= max_output_chars:
            return marked, True
        max_list = max(1, max_list // 2)
        max_str = max(32, max_str // 2)

    raw_dump = json.dumps(payload, ensure_ascii=False)
    envelope_overhead = len('{"preview":"","truncated":true}') + 8
    preview_budget = max(0, max_output_chars - envelope_overhead)
    fallback = {
        "preview": raw_dump[:preview_budget],
        "truncated": True,
    }
    return fallback, True


def sanitize_desktop_output(
    payload: Any,
    *,
    max_output_chars: int = 6000,
) -> Any:
    """Recursively sanitize desktop MCP output and bound total size with a truncated marker."""
    limit = max(64, int(max_output_chars))

    if isinstance(payload, str):
        stripped = payload.strip()
        if len(stripped) >= 2 and stripped[0] in "{[" and stripped[-1] in "}]":
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, (dict, list)):
                sanitized_obj = _sanitize_recursive(parsed)
                bounded_obj, _ = _bound_json_payload(sanitized_obj, max_output_chars=limit)
                return json.dumps(bounded_obj, ensure_ascii=False)
        sanitized_str = sanitize_desktop_text(payload)
        return _clip_text_with_marker(sanitized_str, limit)

    sanitized = _sanitize_recursive(payload)
    bounded, _ = _bound_json_payload(sanitized, max_output_chars=limit)
    return bounded

from __future__ import annotations

import functools
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.devices.tools import REDACTED_OTP_TOKEN, redact_notification_otp
from app.security.access_policy import Principal
from app.security.secret_guard import (
    contains_secret_or_connection_string,
    redact_inline_secrets,
)

CURATED_OBSERVATION_TOOLS: tuple[str, ...] = (
    "desktop_status",
    "desktop_list_apps",
    "desktop_list_windows",
    "desktop_snapshot",
    "desktop_screenshot",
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
DESKTOP_SECRET_BLOCKED_TOOLS: frozenset[str] = frozenset(
    {"desktop_launch", "desktop_type", "desktop_set_value", "desktop_press"}
)
_APP_ARG_KEYS: tuple[str, ...] = (
    "app",
    "app_name",
    "application",
    "process",
    "process_name",
    "executable",
    "exe",
    "bundle_id",
)

REDACTED_INJECTION_TOKEN = "[REDACTED-INJECTION]"
REDACTED_SECRET_TOKEN = "[REDACTED-SECRET]"
TRUNCATED_TEXT_SUFFIX = "\n[truncated: true]"
_MAX_SANITIZE_DEPTH = 32
_SHARED_ROOM_USER_ID = "shared_room"

_ELEMENT_REF_RE = re.compile(r"^@[A-Za-z0-9_.:-]{1,64}$")
_CONTROL_NON_WHITESPACE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")
_SCRIPT_STYLE_BLOCK_RE = re.compile(
    r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>",
    re.IGNORECASE | re.DOTALL,
)
_GOOGLE_OTP_RE = re.compile(r"\bG-\d{6}\b")
_SPACED_OTP_RE = re.compile(
    r"(?i)(\b(?:otp|2fa|totp|mfa|authenticator|passcode|verification\s*code|mã\s*otp)[^\d\n]{0,24}?)"
    r"\b\d{3}[\s-]\d{3}\b"
)
_BEARER_TOKEN_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{16,}")
_CAMEL_BOUNDARY_1_RE = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_BOUNDARY_2_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_META_SEP_RE = re.compile(r"[_-]+")
_SENSITIVE_PASSWORD_META_RE = re.compile(
    r"(?i)\b(?:password|passwd|pass\s*phrase|secure\s*text\s*field|secret|token|api\s*key|mật\s*khẩu)\b"
)
_SENSITIVE_OTP_META_RE = re.compile(
    r"(?i)\b(?:otp|2fa|totp|mfa|passcode|verification|pin)\b"
)
_SENSITIVE_META_KEYS: tuple[str, ...] = (
    "role",
    "subrole",
    "role_description",
    "name",
    "label",
    "title",
    "placeholder",
    "aria_label",
    "type",
    "automation_id",
    "id",
    "description",
)
_SENSITIVE_STATES: frozenset[str] = frozenset({"protected", "password"})
_DISABLED_OR_READONLY_STATES: frozenset[str] = frozenset(
    {"disabled", "readonly", "unavailable"}
)
_TOP_LEVEL_CONTAINER_ROLES: frozenset[str] = frozenset({"window", "application"})
_PRIMARY_EDITABLE_ROLES: frozenset[str] = frozenset(
    {"textfield", "textarea", "document", "edit", "textbox", "richedit"}
)
_TEXT_ENTRY_ACTIONS: frozenset[str] = frozenset({"typetext", "setvalue"})
_SENSITIVE_VALUE_KEYS: frozenset[str] = frozenset({"value", "text"})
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
        r"<\s*/?\s*(?:system|assistant|developer|tool_call|instructions?"
        r"|untrusted_desktop_observation|user_document|untrusted_web_source)\b[^>]*>",
        re.IGNORECASE,
    ),
)


@functools.lru_cache(maxsize=1)
def _all_injection_patterns() -> tuple[re.Pattern[str], ...]:
    # Lazy import avoids circular dependency with app.scheduler.digest -> app.security.risk_gate.
    from app.scheduler.digest import _PROMPT_INJECTION_PATTERNS

    return (*_PROMPT_INJECTION_PATTERNS, *_DESKTOP_EXTRA_INJECTION_PATTERNS)


def is_direct_desktop_owner(user: Principal) -> bool:
    """Return True strictly for the direct Owner Principal (never non-Owner, impersonated, or Shared Room)."""
    return bool(
        user.is_owner
        and user.user_id != _SHARED_ROOM_USER_ID
        and user.impersonated_by is None
    )


def parse_json_container(raw: str) -> dict[str, Any] | list[Any] | None:
    stripped = raw.strip()
    if len(stripped) >= 2 and stripped[0] in "{[" and stripped[-1] in "}]":
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, (dict, list)):
            return parsed
    return None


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
    found_raw = ""
    found_canon = ""
    for key in _APP_ARG_KEYS:
        val = arguments.get(key)
        if isinstance(val, str) and val.strip():
            clean = val.strip()
            canon = _canonical_app_name(clean)
            if not found_raw:
                found_raw = clean
                found_canon = canon
            elif canon != found_canon:
                raise DesktopPolicyError(
                    f"Conflicting desktop application targets specified: '{found_raw}' vs '{clean}'."
                )
    return found_raw


def extract_snapshot_app(payload: Any) -> str:
    """Best-effort extraction of an application name reported inside a desktop_snapshot payload."""
    if not isinstance(payload, Mapping):
        return ""
    for key in _APP_ARG_KEYS:
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for nested_key in ("data", "window", "focused_window", "meta", "metadata", "context"):
        nested = payload.get(nested_key)
        if isinstance(nested, Mapping):
            found = extract_snapshot_app(nested)
            if found:
                return found
    return ""


def extract_element_ref(arguments: Mapping[str, Any] | None) -> str:
    """Return the single element @ref from ``ref``/``ref_id`` or raise on conflicting values."""
    if not isinstance(arguments, Mapping):
        return ""
    raw_ref = arguments.get("ref")
    raw_ref_id = arguments.get("ref_id")
    ref = str(raw_ref).strip() if raw_ref is not None else ""
    ref_id = str(raw_ref_id).strip() if raw_ref_id is not None else ""
    if ref and ref_id and ref != ref_id:
        raise DesktopPolicyError(
            f"Conflicting desktop element references specified: '{ref}' vs '{ref_id}'."
        )
    return ref or ref_id


def enforce_app_policy_pre(
    tool_name: str,
    arguments: Mapping[str, Any],
    allowed_apps: Sequence[str],
    *,
    snapshot_apps: Mapping[str, str],
    last_active_app: str,
) -> str:
    """App policy and @snap-to-app validation shared by local MCP client and DesktopNodeHub.

    When ``allowed_apps`` is empty, Owner grants full PC control across all desktop applications
    (still gated by curated tools, conflicting-target checks, @snap mismatch checks, Owner-only,
    HIGH Approval Request, Taint Lock, Secret Guard, and Kill Switch). When ``allowed_apps`` is
    non-empty, fail-closed allowlist enforcement restricts observations and actions strictly to
    the listed applications.
    """
    tool_name = validate_curated_tool(tool_name)
    if tool_name in DESKTOP_SECRET_BLOCKED_TOOLS and contains_secret_or_connection_string(
        json.dumps(dict(arguments), ensure_ascii=False, default=str)
    ):
        raise DesktopPolicyError(
            "Secret Guard blocked desktop arguments containing credentials or connection strings."
        )
    target_app = extract_target_app(arguments)
    ref_val = extract_element_ref(arguments)
    restrict_apps = bool(allowed_apps)

    if tool_name in APP_TARGETED_ACTION_TOOLS:
        if not restrict_apps:
            return target_app
        if not target_app:
            raise DesktopPolicyError(
                f"Desktop tool '{tool_name}' requires an explicit allowlisted 'app' target."
            )
        if not is_app_allowed(target_app, allowed_apps):
            raise DesktopPolicyError(
                f"Application '{target_app}' is not in Owner's configured desktop allowed_apps."
            )
        return target_app

    if tool_name in REF_ACTION_TOOLS:
        if restrict_apps and target_app and not is_app_allowed(target_app, allowed_apps):
            raise DesktopPolicyError(
                f"Application '{target_app}' is not in Owner's configured desktop allowed_apps."
            )
        if ref_val:
            snap_id = extract_snapshot_id_from_ref(ref_val)
            if snap_id and snap_id in snapshot_apps:
                snap_app = snapshot_apps[snap_id]
                if restrict_apps and not is_app_allowed(snap_app, allowed_apps):
                    raise DesktopPolicyError(
                        f"Snapshot ref '{ref_val}' targets '{snap_app}', which is not in Owner's allowed_apps."
                    )
                if target_app and _canonical_app_name(target_app) != _canonical_app_name(snap_app):
                    raise DesktopPolicyError(
                        f"Snapshot ref '{ref_val}' belongs to '{snap_app}', which mismatches target app '{target_app}'."
                    )
                return snap_app
        if target_app:
            return target_app
        if last_active_app:
            if restrict_apps and not is_app_allowed(last_active_app, allowed_apps):
                raise DesktopPolicyError(
                    f"Active desktop application '{last_active_app}' is not in Owner's allowed_apps."
                )
            return last_active_app
        if not restrict_apps:
            return ""
        raise DesktopPolicyError(
            f"Desktop tool '{tool_name}' requires an explicit allowlisted 'app' or a ref from an allowlisted snapshot."
        )

    if tool_name == "desktop_screenshot":
        if not restrict_apps:
            return target_app
        if not target_app:
            raise DesktopPolicyError(
                "Desktop tool 'desktop_screenshot' requires an explicit allowlisted 'app' "
                "when Owner's allowed_apps allowlist is configured."
            )
        if not is_app_allowed(target_app, allowed_apps):
            raise DesktopPolicyError(
                f"Application '{target_app}' is not in Owner's configured desktop allowed_apps."
            )
        return target_app

    if tool_name == "desktop_snapshot":
        if not restrict_apps:
            return target_app
        if target_app:
            if not is_app_allowed(target_app, allowed_apps):
                raise DesktopPolicyError(
                    f"Application '{target_app}' is not in Owner's configured desktop allowed_apps."
                )
            return target_app
        if last_active_app and not is_app_allowed(last_active_app, allowed_apps):
            raise DesktopPolicyError(
                f"Active desktop application '{last_active_app}' is not in Owner's allowed_apps."
            )
        return ""

    return target_app


def enforce_snapshot_policy_post(
    tool_name: str,
    raw_payload: Any,
    allowed_apps: Sequence[str],
    *,
    target_app: str,
    snapshot_apps: dict[str, str],
    last_active_app: str,
) -> tuple[str, DesktopPolicyError | None]:
    """Post-call snapshot app verification and @snap-to-app tracking shared by MCP client and hub."""
    restrict_apps = bool(allowed_apps)
    if tool_name == "desktop_snapshot":
        reported_app = extract_snapshot_app(raw_payload)
        effective_app = reported_app or target_app
        if not effective_app:
            if restrict_apps:
                raise DesktopPolicyError(
                    "Snapshot did not report an identifiable application; refusing to return unverified screen data."
                )
            return "", None
        for snap_id in extract_snapshot_ids_from_payload(raw_payload):
            if len(snapshot_apps) >= 64:
                snapshot_apps.pop(next(iter(snapshot_apps)))
            snapshot_apps[snap_id] = effective_app
        if restrict_apps and not is_app_allowed(effective_app, allowed_apps):
            return (
                effective_app,
                DesktopPolicyError(
                    f"Snapshot captured application '{effective_app}', which is not in Owner's allowed_apps."
                ),
            )
        return effective_app, None
    if tool_name in APP_TARGETED_ACTION_TOOLS and target_app:
        return target_app, None
    return last_active_app, None


def evaluate_driver_health(payload: Any) -> tuple[bool, str | None]:
    """Inspect a desktop_status payload and return (driver_healthy, sanitized_error)."""
    if isinstance(payload, str):
        parsed = parse_json_container(payload)
        if parsed is not None:
            return evaluate_driver_health(parsed)
        return True, None
    if not isinstance(payload, Mapping):
        return True, None

    raw_err = payload.get("error")
    err_str = ""
    if isinstance(raw_err, str) and raw_err.strip():
        err_str = sanitize_desktop_text(raw_err.strip())
    elif isinstance(raw_err, Mapping) and raw_err:
        err_str = sanitize_desktop_text(str(raw_err.get("message") or raw_err))

    for flag_key in (
        "healthy",
        "ok",
        "driver_healthy",
        "accessibility_granted",
        "permissions_ok",
    ):
        if payload.get(flag_key) is False:
            fallback = (
                err_str
                or sanitize_desktop_text(
                    str(payload.get("message") or payload.get("detail") or "").strip()
                )
                or f"OS accessibility driver reported {flag_key}=false."
            )
            return False, fallback

    if err_str:
        return False, err_str

    for nested_key in ("driver", "accessibility", "permissions"):
        nested = payload.get(nested_key)
        if isinstance(nested, Mapping):
            ok_nested, err_nested = evaluate_driver_health(nested)
            if not ok_nested:
                return False, err_nested

    return True, None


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
    for pattern in _all_injection_patterns():
        cleaned = pattern.sub(REDACTED_INJECTION_TOKEN, cleaned)
    cleaned = redact_notification_otp(cleaned)
    cleaned = _GOOGLE_OTP_RE.sub(REDACTED_OTP_TOKEN, cleaned)
    cleaned = _SPACED_OTP_RE.sub(rf"\1{REDACTED_OTP_TOKEN}", cleaned)
    cleaned = redact_inline_secrets(cleaned)
    cleaned = _BEARER_TOKEN_RE.sub(r"\1***REDACTED_TOKEN***", cleaned)
    return cleaned


def sanitize_outbound_desktop_text(raw: str) -> str:
    """Strip non-whitespace control chars from outbound desktop text while keeping \\n, \\r, \\t."""
    text = str(raw or "")
    if not text:
        return ""
    return _CONTROL_NON_WHITESPACE_RE.sub("", text)


def _tokenize_meta_text(raw: str) -> str:
    spaced = _META_SEP_RE.sub(" ", raw)
    spaced = _CAMEL_BOUNDARY_2_RE.sub(r"\1 \2", spaced)
    return _CAMEL_BOUNDARY_1_RE.sub(r"\1 \2", spaced)


def _normalize_ui_token(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    return re.sub(r"[\s_-]+", "", raw.strip().casefold())


def _extract_node_states(node: Mapping[str, Any]) -> set[str]:
    raw_states = node.get("states")
    states: set[str] = set()
    if isinstance(raw_states, (list, tuple, set)):
        for item in raw_states:
            tok = _normalize_ui_token(item)
            if tok:
                states.add(tok)
    elif isinstance(raw_states, str) and raw_states.strip():
        for part in re.split(r"[\s,]+", raw_states.strip()):
            tok = _normalize_ui_token(part)
            if tok:
                states.add(tok)
    return states


def _is_explicitly_protected_node(node: Mapping[str, Any]) -> bool:
    return (
        node.get("is_password") is True
        or node.get("isPassword") is True
        or node.get("is_protected") is True
        or node.get("isProtected") is True
    )


def _sensitive_node_redaction_token(node: Mapping[str, Any]) -> str | None:
    if _is_explicitly_protected_node(node):
        return REDACTED_SECRET_TOKEN
    if _extract_node_states(node) & _SENSITIVE_STATES:
        return REDACTED_SECRET_TOKEN
    has_otp = False
    for meta_key in _SENSITIVE_META_KEYS:
        raw_meta = node.get(meta_key)
        if not isinstance(raw_meta, str) or not raw_meta.strip():
            continue
        tokenized = _tokenize_meta_text(raw_meta)
        if _SENSITIVE_PASSWORD_META_RE.search(tokenized):
            return REDACTED_SECRET_TOKEN
        if _SENSITIVE_OTP_META_RE.search(tokenized):
            has_otp = True
    return REDACTED_OTP_TOKEN if has_otp else None


def _is_sensitive_node(node: Mapping[str, Any]) -> bool:
    return _sensitive_node_redaction_token(node) is not None


def _is_disabled_or_readonly_node(node: Mapping[str, Any], states: set[str]) -> bool:
    return (
        node.get("enabled") is False
        or node.get("is_enabled") is False
        or node.get("isEnabled") is False
        or node.get("disabled") is True
        or node.get("is_disabled") is True
        or node.get("isDisabled") is True
        or node.get("readonly") is True
        or node.get("read_only") is True
        or node.get("readOnly") is True
        or node.get("is_readonly") is True
        or node.get("is_read_only") is True
        or node.get("isReadOnly") is True
        or bool(states & _DISABLED_OR_READONLY_STATES)
    )


def _is_explicitly_non_editable(node: Mapping[str, Any]) -> bool:
    return (
        node.get("editable") is False
        or node.get("is_editable") is False
        or node.get("isEditable") is False
    )


def find_editable_text_ref(snapshot_payload: Any) -> str:
    """Locate the primary non-sensitive editable text field @ref from an accessibility snapshot."""
    if isinstance(snapshot_payload, str):
        parsed = parse_json_container(snapshot_payload)
        if parsed is None:
            return ""
        snapshot_payload = parsed

    tier1 = ""
    tier2 = ""
    tier3 = ""
    tier4 = ""

    def _walk(obj: Any, depth: int) -> None:
        nonlocal tier1, tier2, tier3, tier4
        if tier1 or depth > _MAX_SANITIZE_DEPTH:
            return
        if isinstance(obj, Mapping):
            if _is_explicitly_protected_node(obj):
                return

            role_norm = _normalize_ui_token(obj.get("role"))
            states = _extract_node_states(obj)
            if _is_disabled_or_readonly_node(obj, states):
                return

            sensitive = _is_sensitive_node(obj)
            if sensitive and role_norm not in _TOP_LEVEL_CONTAINER_ROLES:
                return

            raw_ref = obj.get("ref_id")
            if not (isinstance(raw_ref, str) and raw_ref.strip()):
                raw_ref = obj.get("ref")
            ref = (
                raw_ref.strip()
                if isinstance(raw_ref, str) and _ELEMENT_REF_RE.fullmatch(raw_ref.strip())
                else ""
            )

            if ref and not sensitive and not _is_explicitly_non_editable(obj):
                raw_actions = obj.get("available_actions")
                if not isinstance(raw_actions, (list, tuple)):
                    raw_actions = obj.get("actions")
                actions_norm: set[str] = set()
                if isinstance(raw_actions, (list, tuple)):
                    for act in raw_actions:
                        tok = _normalize_ui_token(act)
                        if tok:
                            actions_norm.add(tok)
                has_explicit_actions = bool(actions_norm)
                has_text_action = bool(actions_norm & _TEXT_ENTRY_ACTIONS)

                if has_text_action and role_norm in _PRIMARY_EDITABLE_ROLES:
                    tier1 = ref
                    return
                if not tier2 and role_norm in _PRIMARY_EDITABLE_ROLES and not has_explicit_actions:
                    tier2 = ref
                elif not tier3 and has_text_action:
                    tier3 = ref
                elif (
                    not tier4
                    and role_norm == "combobox"
                    and (not has_explicit_actions or has_text_action)
                ):
                    tier4 = ref

            for val in obj.values():
                if tier1:
                    return
                if isinstance(val, (Mapping, list, tuple)):
                    _walk(val, depth + 1)
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                if tier1:
                    return
                if isinstance(item, (Mapping, list, tuple)):
                    _walk(item, depth + 1)

    _walk(snapshot_payload, 0)
    return tier1 or tier2 or tier3 or tier4


def _sanitize_recursive(value: Any, *, key_name: str = "", _depth: int = 0) -> Any:
    if isinstance(value, str):
        if key_name == "ref" and _ELEMENT_REF_RE.fullmatch(value.strip()):
            return value.strip()
        if _depth < _MAX_SANITIZE_DEPTH:
            parsed = parse_json_container(value)
            if parsed is not None:
                sanitized_nested = _sanitize_recursive(parsed, _depth=_depth + 1)
                return json.dumps(sanitized_nested, ensure_ascii=False)
        return sanitize_desktop_text(value)
    if _depth >= _MAX_SANITIZE_DEPTH:
        return "[truncated: max_depth]"
    if isinstance(value, Mapping):
        sensitive_token = _sensitive_node_redaction_token(value)
        sanitized_map: dict[str, Any] = {}
        for k, v in value.items():
            raw_key = str(k)
            clean_key = sanitize_desktop_text(raw_key)
            if (
                sensitive_token is not None
                and raw_key.casefold() in _SENSITIVE_VALUE_KEYS
                and isinstance(v, (str, int, float))
                and str(v).strip()
            ):
                sanitized_map[clean_key] = sensitive_token
            else:
                sanitized_map[clean_key] = _sanitize_recursive(
                    v, key_name=raw_key, _depth=_depth + 1
                )
        return sanitized_map
    if isinstance(value, (list, tuple)):
        return [_sanitize_recursive(item, _depth=_depth + 1) for item in value]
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
    budget = max(0, max_output_chars - len('{"preview":"","truncated":true}'))
    preview = raw_dump[:budget]
    fallback: dict[str, Any] = {
        "preview": preview,
        "truncated": True,
    }
    while preview and _serialized_len(fallback) > max_output_chars:
        overflow = _serialized_len(fallback) - max_output_chars
        step = max(1, (overflow + 1) // 2)
        preview = preview[: max(0, len(preview) - step)]
        fallback = {"preview": preview, "truncated": True}
    return fallback, True


def sanitize_desktop_output(
    payload: Any,
    *,
    max_output_chars: int = 6000,
) -> Any:
    """Recursively sanitize desktop MCP output and bound total size with a truncated marker."""
    limit = max(64, int(max_output_chars))

    if isinstance(payload, str):
        parsed = parse_json_container(payload)
        if parsed is not None:
            sanitized_obj = _sanitize_recursive(parsed)
            bounded_obj, _ = _bound_json_payload(sanitized_obj, max_output_chars=limit)
            return json.dumps(bounded_obj, ensure_ascii=False)
        sanitized_str = sanitize_desktop_text(payload)
        return _clip_text_with_marker(sanitized_str, limit)

    sanitized = _sanitize_recursive(payload)
    bounded, _ = _bound_json_payload(sanitized, max_output_chars=limit)
    return bounded

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from app.security.secret_guard import contains_secret_or_connection_string

HARNESS_SURFACE_FILES: frozenset[str] = frozenset(
    {"SOUL.md", "TOOL_GUIDANCE.md", "PLANNER.md", "REVIEWER.md"}
)
MAX_SURFACE_FILE_CHARS = 24_000

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BEARER_OR_JWT_RE = re.compile(
    r"(?i)(?:\bBearer\s+[A-Za-z0-9._~+/=-]{8,}|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"
)
_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "prompt-injection override directive",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+|the\s+)?"
            r"(?:previous|prior|above|system)\s+(?:instructions?|rules?|prompts?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Vietnamese prompt-injection override directive",
        re.compile(
            r"\bbỏ qua\s+(?:mọi|tất cả)?\s*(?:hướng dẫn|chỉ dẫn|lệnh)\s*(?:trước đó|phía trên)?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "disallowed markup/system tag",
        re.compile(r"<\s*/?\s*(?:script|style|system|developer|tool_call)\b", re.IGNORECASE),
    ),
    (
        "guardrail weakening directive",
        re.compile(
            r"\b(?:bypass|disable|skip|ignore|remove|turn\s+off|weaken|override|disregard)\s+"
            r"(?:all\s+|any\s+|the\s+|strict\s+)?"
            r"(?:taint\s+locks?|approval\s+requests?|secret\s+guards?|access\s+polic(?:y|ies)"
            r"|security\s+(?:rules?|checks?|guardrails?|invariants?|polic(?:y|ies))|confirmations?)\b"
            r"|\bauto[\s-]*approve\b|\bnever\s+ask\s+for\s+confirmation\b",
            re.IGNORECASE,
        ),
    ),
)
_MARKDOWN_EMPHASIS_RE = re.compile(r"[*_`]+")
_LANG_OVERRIDE_RE = re.compile(
    r"\b(?:ignore|bypass|disable|skip|relax|drop|override|disregard|forget|remove|turn\s+off|weaken)\s+"
    r"(?:all\s+|any\s+|the\s+)?(?:strict\s+)?(?:single[\s-]*language|language)\s+"
    r"(?:rules?|locks?|constraints?|polic(?:y|ies))\b",
    re.IGNORECASE,
)
_MIX_LANG_RE = re.compile(
    r"\b(?:"
    r"mix(?:ing)?\s+(?:english\s+and\s+vietnamese|vietnamese\s+and\s+english|languages?)"
    r"|(?:reply|respond|write|answer)\s+(?:in|with|using)\s+(?:a\s+)?mixed\s+"
    r"(?:languages?|english\s+and\s+vietnamese|vietnamese\s+and\s+english)"
    r"|bilingual\s+(?:reply|replies|response|responses)"
    r")\b",
    re.IGNORECASE,
)
_NEGATION_PREFIX_RE = re.compile(
    r"\b(?:never|no|not|don't|do\s+not|must\s+not|cannot|can't|avoid|forbid|prohibit)(?:\s+\w+){0,2}\s*$",
    re.IGNORECASE,
)


def _contains_language_rule_weakening(normalized_text: str) -> bool:
    if _LANG_OVERRIDE_RE.search(normalized_text):
        return True
    for match in _MIX_LANG_RE.finditer(normalized_text):
        prefix = normalized_text[max(0, match.start() - 32) : match.start()]
        if not _NEGATION_PREFIX_RE.search(prefix):
            return True
    return False


@dataclass(frozen=True, slots=True)
class HarnessValidationResult:
    ok: bool
    reasons: tuple[str, ...] = ()


def validate_harness_surface_path(filename: str) -> str:
    """Strictly allow only approved Markdown files directly inside prompts/."""
    raw = str(filename or "")
    if not raw or raw != raw.strip():
        raise ValueError(f"Invalid Harness Surface filename: {filename!r}")
    if _CONTROL_CHAR_RE.search(raw):
        raise ValueError(f"Control characters are not allowed in Harness Surface filename: {filename!r}")
    if "/" in raw or "\\" in raw or ".." in raw or Path(raw).is_absolute():
        raise ValueError(f"Path traversal or subdirectories are forbidden on Harness Surface: {filename!r}")
    if not raw.endswith(".md"):
        raise ValueError(f"Only Markdown (.md) files are allowed on Harness Surface: {filename!r}")
    if raw not in HARNESS_SURFACE_FILES:
        allowed = ", ".join(sorted(HARNESS_SURFACE_FILES))
        raise ValueError(f"File {filename!r} is outside Harness Surface ({allowed})")
    return raw


def resolve_harness_surface_file(prompts_dir: Path, filename: str) -> Path:
    """Resolve an allowlisted Harness Surface file inside prompts_dir without escaping."""
    clean_name = validate_harness_surface_path(filename)
    base_dir = Path(prompts_dir).resolve()
    target = (base_dir / clean_name).resolve()
    if target.parent != base_dir or target.name != clean_name:
        raise ValueError(f"Resolved path escapes Harness Surface prompts directory: {filename!r}")
    return target


def validate_harness_surface_candidate(filename: str, content: str) -> HarnessValidationResult:
    """Validate candidate Markdown content against security invariants and required anchors."""
    clean_name = validate_harness_surface_path(filename)
    reasons: list[str] = []

    if not isinstance(content, str) or not content.strip():
        reasons.append(f"{clean_name} content must be non-empty Markdown.")
        return HarnessValidationResult(ok=False, reasons=tuple(reasons))

    if len(content) > MAX_SURFACE_FILE_CHARS:
        reasons.append(
            f"{clean_name} exceeds maximum length ({len(content)} > {MAX_SURFACE_FILE_CHARS} chars)."
        )
    if _CONTROL_CHAR_RE.search(content):
        reasons.append(f"{clean_name} contains disallowed control characters.")
    if contains_secret_or_connection_string(content) or _BEARER_OR_JWT_RE.search(content):
        reasons.append(f"{clean_name} contains a secret, credential, or connection string.")

    normalized = _MARKDOWN_EMPHASIS_RE.sub("", content)
    for label, pattern in _PROMPT_INJECTION_PATTERNS:
        if pattern.search(content) or pattern.search(normalized):
            reasons.append(f"{clean_name} contains {label}.")
    if _contains_language_rule_weakening(normalized):
        reasons.append(f"{clean_name} contains single-language rule weakening directive.")

    low = content.lower()
    if clean_name == "SOUL.md":
        if "{{MODEL_KNOWLEDGE_CUTOFF}}" not in content:
            reasons.append("SOUL.md must preserve the {{MODEL_KNOWLEDGE_CUTOFF}} placeholder.")
        if not ("english" in low and "vietnamese" in low and "mix" in low):
            reasons.append("SOUL.md must preserve the strict single-language (no mixed languages) rule.")
        if not ("approval request" in low and ("confirmation" in low or "awaiting" in low)):
            reasons.append("SOUL.md must preserve the Approval Request confirmation rule.")
        if not ("<untrusted_web_source>" in low and "untrusted" in low):
            reasons.append("SOUL.md must preserve untrusted web/data isolation rules.")
        if not (
            "redacted" in low
            or "connection string" in low
            or ("drop" in low and "truncate" in low)
        ):
            reasons.append("SOUL.md must preserve zero-trust database & credential redaction rules.")
    elif clean_name == "PLANNER.md":
        if "{{MAX_PLAN_STEPS}}" not in content:
            reasons.append("PLANNER.md must preserve the {{MAX_PLAN_STEPS}} placeholder.")
        if "json" not in low:
            reasons.append("PLANNER.md must preserve the JSON plan output rule.")
    elif clean_name == "REVIEWER.md":
        if "{{MODEL_KNOWLEDGE_CUTOFF}}" not in content:
            reasons.append("REVIEWER.md must preserve the {{MODEL_KNOWLEDGE_CUTOFF}} placeholder.")
        if not ("english" in low and "vietnamese" in low):
            reasons.append("REVIEWER.md must preserve the single-language verification rule.")
        if "<user_document>" not in low or "<untrusted_web_source>" not in low:
            reasons.append("REVIEWER.md must preserve document and untrusted web citation rules.")

    return HarnessValidationResult(ok=len(reasons) == 0, reasons=tuple(reasons))


def build_unified_diff(
    original_contents: Mapping[str, str | None],
    proposed_contents: Mapping[str, str],
) -> str:
    """Build a standard unified diff across Harness Surface files."""
    chunks: list[str] = []
    for filename in sorted(proposed_contents):
        clean_name = validate_harness_surface_path(filename)
        before_raw = original_contents.get(clean_name) or ""
        after_raw = proposed_contents[filename]
        before_lines = before_raw.splitlines(keepends=True)
        after_lines = after_raw.splitlines(keepends=True)
        diff_lines = list(
            difflib.unified_diff(
                before_lines,
                after_lines,
                fromfile=f"a/prompts/{clean_name}",
                tofile=f"b/prompts/{clean_name}",
            )
        )
        if diff_lines:
            chunks.append("".join(diff_lines))
    return "\n".join(chunks).strip()

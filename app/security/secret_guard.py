from __future__ import annotations

import re

# 1. URI credentials: scheme://user:password@host
_URI_CRED_RE = re.compile(
    r"\b([a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@'\"`]+:)([^@\s'\"`]+)(@)"
)

# 2. Database connection URIs (even without inline user:pass or after redaction)
_DB_URI_RE = re.compile(
    r"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis(?:s)?|amqp(?:s)?|mssql|sqlserver|sqlite3?)://\S+",
    flags=re.IGNORECASE,
)

# 3. ODBC / ADO.NET key-value connection strings (e.g. Server=...;Database=...;Pwd=...)
_ODBC_CONN_RE = re.compile(
    r"\b(?:Server|Data\s+Source|Host)\s*=\s*[^;\n]{2,};[^;\n]*(?:Database|Initial\s+Catalog|Uid|User\s+ID|Pwd|Password)\s*=",
    flags=re.IGNORECASE,
)

# 4. Key-value password / secret assignments (e.g. Password=Secret123; or api_key=...)
_KV_PASSWORD_RE = re.compile(
    r"\b(password|pwd|passwd|api[_-]?key|secret[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token)"
    r"(\s*=\s*['\"]?)"
    r"(?!\*+\b|\[REDACTED|REDACTED)([^\s;'\",]{4,})",
    flags=re.IGNORECASE,
)

# 5. Well-known API token formats & PEM private keys
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:"
    r"sk-(?:proj-)?[A-Za-z0-9_-]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|xox[baprs]-[A-Za-z0-9-]{16,}"
    r"|ya29\.[A-Za-z0-9._-]{16,}"
    r"|GOCSPX-[A-Za-z0-9_-]{12,}"
    r"|1//[A-Za-z0-9_-]{16,}"
    r"|agdn_(?:pair_)?[A-Za-z0-9_-]{16,}"
    r")\b"
)
_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)


def contains_secret_or_connection_string(text: str) -> bool:
    """Return True if text contains an inline secret, API key, or database connection string."""
    if not text:
        return False
    return bool(
        _URI_CRED_RE.search(text)
        or _DB_URI_RE.search(text)
        or _ODBC_CONN_RE.search(text)
        or _KV_PASSWORD_RE.search(text)
        or _KNOWN_TOKEN_RE.search(text)
        or _PEM_PRIVATE_KEY_RE.search(text)
    )


def has_unredacted_secret(text: str) -> bool:
    """Return True if text still contains an unredacted password, credential, or private key."""
    if not text:
        return False
    if "***REDACTED***" not in text:
        if _URI_CRED_RE.search(text):
            return True
    else:
        for match in _URI_CRED_RE.finditer(text):
            if match.group(2) != "***REDACTED***":
                return True
    return bool(
        _KV_PASSWORD_RE.search(text)
        or _KNOWN_TOKEN_RE.search(text)
        or _PEM_PRIVATE_KEY_RE.search(text)
    )


def redact_inline_secrets(text: str) -> str:
    """Mask inline URI passwords, key-value passwords, API tokens, and PEM private keys."""
    if not text:
        return text
    redacted = _PEM_PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", text)
    redacted = _URI_CRED_RE.sub(r"\1***REDACTED***\3", redacted)
    redacted = _KV_PASSWORD_RE.sub(r"\1\2***REDACTED***", redacted)
    redacted = _KNOWN_TOKEN_RE.sub("***REDACTED_KEY***", redacted)
    return redacted

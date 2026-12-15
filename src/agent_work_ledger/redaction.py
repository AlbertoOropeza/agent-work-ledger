"""Secret redaction applied before anything reaches DB, FTS, resume pack, or MCP."""
from __future__ import annotations

import re

REDACTED = "[REDACTED]"

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Private key blocks
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
     "[REDACTED PRIVATE KEY]"),
    # Authorization headers / bearer tokens
    (re.compile(r"(?i)\b(authorization\s*:\s*(?:bearer|basic)\s+)[A-Za-z0-9._\-+/=]+"), r"\1" + REDACTED),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{10,}"), "Bearer " + REDACTED),
    # JWTs
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), REDACTED),
    # AWS access key id
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), REDACTED),
    # Databricks tokens
    (re.compile(r"\bdapi[0-9a-f]{16,}\b"), REDACTED),
    # GitHub / generic prefixed tokens
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{10,}\b"), REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), REDACTED),
    # Connection strings with passwords: scheme://user:pass@host
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]{0,31}://[^/\s:@]{1,128}:)[^@\s]{1,256}(@)"), r"\1" + REDACTED + r"\2"),
    # Azure-style connection string segments
    (re.compile(r"(?i)\b(AccountKey|SharedAccessKey|SharedAccessSignature|Password|Pwd)\s*=\s*[^;\s]+"),
     r"\1=" + REDACTED),
    # KEY=value / KEY: value assignments for secret-looking keys
    (re.compile(
        r"(?i)\b([A-Z0-9_]{0,64}?(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|ACCESS_KEY|PRIVATE_KEY|"
        r"CLIENT_SECRET|SESSION|COOKIE|CREDENTIAL)[A-Z0-9_]{0,64}\s*[=:]\s*)"
        r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"),
     r"\1" + REDACTED),
    # API-key headers (hyphenated, not matched by assignment pattern)
    (re.compile(r"(?i)\b((?:x-)?api[-_]?key\s*[:=]\s*)[^\s,;]+"), r"\1" + REDACTED),
    (re.compile(r"(?i)\b(auth[-_]?token|access[-_]?token|refresh[-_]?token|id[-_]?token)\s*[:=]\s*[^\s,;]+"),
     r"\1=" + REDACTED),
    # Cookie headers
    (re.compile(r"(?i)\b(cookie\s*:\s*)[^\n]+"), r"\1" + REDACTED),
]


def redact(text: str | None) -> str:
    if not text:
        return ""
    out = str(text)
    for pattern, replacement in _PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def contains_secret(text: str | None) -> bool:
    return bool(text) and redact(text) != text

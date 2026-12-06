"""Secret, token, and account-ID redaction and client-safe notice sanitization helpers."""

from __future__ import annotations

import re
from typing import Final

MAX_SAFE_MESSAGE_CHARS: Final = 300

_TOKEN_QUERY_RE: Final = re.compile(r"([?&]t=)[^&\s\"'>]+", re.IGNORECASE)
_ACCT_TAG_RE: Final = re.compile(
    r"(<(?:acctId|accountId|acctCode)>\s*)[^<]+(\s*</(?:acctId|accountId|acctCode)>)",
    re.IGNORECASE,
)
_ACCT_QUOTED_RE: Final = re.compile(
    r"\b(acctId|accountId|acctCode|account|ClientAccountID)(\s*[:=]\s*)([\"'])[^\"']*\3",
    re.IGNORECASE,
)
_ACCT_ATTR_RE: Final = re.compile(
    r"\b(acctId|accountId|acctCode|account|ClientAccountID)(\s*[:=]\s*)([^\s,;>\"']+)",
    re.IGNORECASE,
)
_TRACEBACK_RE: Final = re.compile(
    r"\bTraceback\s*\(most recent call last\):.*", re.IGNORECASE | re.DOTALL
)
_TOKEN_KV_QUOTED_RE: Final = re.compile(
    r"\b(token|api_?key|secret|password|authorization)(\s*[:=]\s*)([\"'])[^\"']*\3",
    re.IGNORECASE,
)
_TOKEN_KV_RE: Final = re.compile(
    r"\b(token|api_?key|secret|password|authorization)(\s*[:=]\s*)([^\s,;>\"']+)",
    re.IGNORECASE,
)
_BARE_IBKR_ACCT_RE: Final = re.compile(r"\b(?:DU|DF|U)\d{5,10}\b")
_CONTROL_RE: Final = re.compile(r"[\x00-\x1f\x7f]+")
_SPACE_RE: Final = re.compile(r"\s+")


def redact_flex_secrets(text: str, token: str | None = None) -> str:
    """Redact Flex tokens (`t=...`) and account IDs from logs and error messages."""
    redacted = _TOKEN_QUERY_RE.sub(r"\1[REDACTED]", text)
    redacted = _ACCT_TAG_RE.sub(r"\1[REDACTED]\2", redacted)
    redacted = _ACCT_QUOTED_RE.sub(r"\1\2\3[REDACTED]\3", redacted)
    redacted = _ACCT_ATTR_RE.sub(r"\1\2[REDACTED]", redacted)
    if token:
        cleaned = token.strip()
        if cleaned:
            redacted = redacted.replace(cleaned, "[REDACTED]")
    return redacted


def sanitize_client_notice(text: str, *, max_chars: int = MAX_SAFE_MESSAGE_CHARS) -> str:
    """Redact secrets/account IDs, strip tracebacks/controls, flatten to 1 line, and cap length."""
    cleaned = _TRACEBACK_RE.sub("[REDACTED_TRACEBACK]", text)
    cleaned = redact_flex_secrets(cleaned)
    cleaned = _TOKEN_KV_QUOTED_RE.sub(r"\1\2\3[REDACTED]\3", cleaned)
    cleaned = _TOKEN_KV_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _BARE_IBKR_ACCT_RE.sub("[REDACTED]", cleaned)
    flat = _SPACE_RE.sub(" ", _CONTROL_RE.sub(" ", cleaned)).strip()
    if len(flat) > max_chars:
        flat = flat[: max_chars - 3].rstrip() + "..."
    return flat

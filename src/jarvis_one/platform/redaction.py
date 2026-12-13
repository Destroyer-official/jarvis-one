"""
Redaction helpers for security tool output.

Burp traffic routinely contains cookies, bearer tokens, basic-auth headers and
session identifiers. Nothing leaves the security plugin without passing through
`redact()`; raw values never reach logs or the gateway response.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

REDACTED = "[REDACTED]"

SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-auth-token",
        "api-key",
        "apikey",
        "api_key",
        "access_token",
        "refresh_token",
        "id_token",
        "token",
        "password",
        "passwd",
        "secret",
        "client_secret",
        "session",
        "sessionid",
        "session_id",
        "csrf",
        "csrf_token",
        "xsrf",
        "jwt",
        "bearer",
    }
)

# Header-style patterns inside free text (e.g. raw HTTP history).
_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?im)^(\s*(?:authorization|proxy-authorization)\s*:\s*)(.+)$"),
        r"\1" + REDACTED,
    ),
    (re.compile(r"(?im)^(\s*(?:cookie|set-cookie)\s*:\s*)(.+)$"), r"\1" + REDACTED),
    (
        re.compile(r"(?im)^(\s*(?:x-api-key|x-auth-token|api-key)\s*:\s*)(.+)$"),
        r"\1" + REDACTED,
    ),
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1" + REDACTED),
    (re.compile(r"(?i)\b(Basic\s+)[A-Za-z0-9+/=]+"), r"\1" + REDACTED),
)

_DEFAULT_MAX_STRING = 4000
_DEFAULT_MAX_ITEMS = 200
_DEFAULT_DEPTH = 8


def _redact_text(text: str) -> str:
    for pattern, replacement in _TEXT_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact(
    value: Any,
    *,
    max_string: int = _DEFAULT_MAX_STRING,
    max_items: int = _DEFAULT_MAX_ITEMS,
    max_depth: int = _DEFAULT_DEPTH,
) -> Any:
    """Return a JSON-safe copy of `value` with secrets removed and size capped."""
    return _redact(value, max_string, max_items, max_depth, 0)


def _redact(value: Any, max_string: int, max_items: int, max_depth: int, depth: int) -> Any:
    if depth > max_depth:
        return "[TRUNCATED: depth]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        redacted = _redact_text(value)
        if len(redacted) > max_string:
            return redacted[: max_string - 1] + "…"
        return redacted
    if isinstance(value, Mapping):
        output: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= max_items:
                output["__truncated__"] = f"{len(value) - max_items} keys omitted"
                break
            key_text = str(key)
            if key_text.lower() in SENSITIVE_KEYS:
                output[key_text] = REDACTED
            else:
                output[key_text] = _redact(item, max_string, max_items, max_depth, depth + 1)
        return output
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        redacted_items = [
            _redact(item, max_string, max_items, max_depth, depth + 1)
            for item in items[:max_items]
        ]
        if len(items) > max_items:
            redacted_items.append(f"[TRUNCATED: {len(items) - max_items} items]")
        return redacted_items

    if hasattr(value, "model_dump"):
        try:
            return _redact(value.model_dump(), max_string, max_items, max_depth, depth)
        except Exception:  # noqa: BLE001
            pass
    return _redact(str(value), max_string, max_items, max_depth, depth)

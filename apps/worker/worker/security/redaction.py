"""Secret redaction for traces and provider-bound text.

Two layers:
* key-based: values under keys that look sensitive (password, secret, token,
  api_key, authorization, credential, private_key) are replaced entirely;
* pattern-based: secret-shaped substrings (OpenAI/Anthropic-style keys, AWS
  access keys, bearer tokens, JWTs, PEM private keys) are masked anywhere.

Traces are redacted because they are broadcast (WebSocket) and copied into
analytics storage. Checkpoints keep raw step inputs for correct recovery; they
live in Postgres behind the same ownership checks as the run itself.
"""

from __future__ import annotations

import re
from typing import Any

MASK = "[REDACTED]"

# "token" but not token *counts* (input_tokens, max_tokens) or "tokenizer":
# audit A-SEC-8 found budget snapshots losing their token figures.
_SENSITIVE_KEY = re.compile(
    r"(pass(word)?|secret|token(?!s|izer)|api[_-]?key|authorization|credential|private[_-]?key)",
    re.I,
)
_PATTERNS = [
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}"),  # OpenAI / Anthropic style
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),  # AWS access key id
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),  # Google API key (Gemini; audit B-9)
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}", re.I),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),  # JWT
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
]


# Passwords inside URLs (connection strings in exception messages): the rest of
# the URL is kept so the error stays diagnosable.
_URL_PASSWORD = re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:)[^\s@/]+@", re.I)


def scrub_text(text: str) -> tuple[str, int]:
    """Mask secret-shaped substrings. Returns (text, number of masks)."""
    count = 0
    for pattern in _PATTERNS:
        text, n = pattern.subn(MASK, text)
        count += n
    text, n = _URL_PASSWORD.subn(rf"\1{MASK}@", text)
    return text, count + n


def install_log_scrubbing() -> None:
    """Scrub every log record's message, string arguments and traceback
    (the API has the same factory in app/core/safe_logging.py)."""
    import logging

    previous = logging.getLogRecordFactory()
    if getattr(previous, "_stagehand_scrubbing", False):
        return
    formatter = logging.Formatter()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        try:
            if isinstance(record.msg, str):
                record.msg = scrub_text(record.msg)[0]
            if isinstance(record.args, tuple):
                record.args = tuple(scrub_text(a)[0] if isinstance(a, str) else
                                    scrub_text(str(a))[0] if isinstance(a, BaseException) else a
                                    for a in record.args)
            if record.exc_info and record.exc_info[0] is not None:
                record.exc_text = scrub_text(formatter.formatException(record.exc_info))[0]
        except Exception:  # noqa: BLE001 - logging must never raise
            pass
        return record

    factory._stagehand_scrubbing = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)


def redact(value: Any, _depth: int = 0) -> Any:
    """Recursively redact a JSON-like structure (bounded depth)."""
    if _depth > 12:
        return MASK
    if isinstance(value, dict):
        return {
            k: (MASK if isinstance(k, str) and _SENSITIVE_KEY.search(k) else redact(v, _depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v, _depth + 1) for v in value]
    if isinstance(value, str):
        return scrub_text(value)[0]
    return value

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
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}", re.I),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),  # JWT
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
]


def scrub_text(text: str) -> tuple[str, int]:
    """Mask secret-shaped substrings. Returns (text, number of masks)."""
    count = 0
    for pattern in _PATTERNS:
        text, n = pattern.subn(MASK, text)
        count += n
    return text, count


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

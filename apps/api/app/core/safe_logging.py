"""Scrub secret-shaped text from every log record (Phase 20).

Nothing in the codebase logs credentials on purpose; the risk is text we do
not control: exception messages carrying connection URLs with passwords, or
provider errors that echo a key or header. A log-record factory masks:
- API keys (``sk-...``, AWS ``AKIA...``), bearer tokens, JWTs, PEM private keys;
- passwords in URLs (``scheme://user:password@host``);
- the refresh cookie value.

It scrubs the message, each string argument (argument tuples are kept, since
uvicorn's access formatter unpacks them) and the formatted traceback.
"""

from __future__ import annotations

import logging
import re
from typing import Any

MASK = "[REDACTED]"
_PATTERNS = [
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}"), MASK),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), MASK),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), MASK),  # Google API key (audit B-9)
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}", re.I), f"Bearer {MASK}"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), MASK),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), MASK),
    (re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:)[^\s@/]+@", re.I), rf"\1{MASK}@"),
    (re.compile(r"(stagehand_refresh=)[^;\s]+"), rf"\1{MASK}"),
]


def scrub(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def _scrub_arg(value: Any) -> Any:
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, BaseException):
        return scrub(str(value))
    return value


_installed = False


def install() -> None:
    """Idempotently wrap the global log-record factory."""
    global _installed
    if _installed:
        return
    previous = logging.getLogRecordFactory()
    formatter = logging.Formatter()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        try:
            if isinstance(record.msg, str):
                record.msg = scrub(record.msg)
            if isinstance(record.args, tuple):
                record.args = tuple(_scrub_arg(a) for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: _scrub_arg(v) for k, v in record.args.items()}
            if record.exc_info and record.exc_info[0] is not None:
                record.exc_text = scrub(formatter.formatException(record.exc_info))
        except Exception:  # noqa: BLE001 - logging must never raise
            pass
        return record

    logging.setLogRecordFactory(factory)
    _installed = True

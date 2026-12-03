"""locate_evidence — where in a document does each extracted value appear?

Given page texts (from native extraction or OCR) and extracted fields, finds
the page and a short snippet for every value, with the same tolerant matching
as ``field_grounding`` (numbers in any common format, ISO dates against
written dates, case-insensitive strings). A value that appears nowhere is
reported as ``found: false``: the caller decides whether that means "needs
review" or "invented". A null value is reported as missing, not searched.

Read-only and pure: safe to retry. Page text is data, never instructions.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from worker.tools.base import LenientModel, Tool
from worker.tools.grounding import is_grounded

_SNIPPET = 60


class PageText(BaseModel):
    page: int = Field(ge=1, le=10_000)
    text: str = Field(default="", max_length=60_000)


class EvidenceInput(LenientModel):
    pages: list[PageText] = Field(min_length=1, max_length=60)
    fields: dict[str, Any] = Field(default_factory=dict, max_length=50)


class EvidenceOutput(BaseModel):
    evidence: dict[str, Any]
    missing: list[str]
    not_found: list[str]


def _span(value: Any, text: str) -> tuple[int, int] | None:
    """Character span of the first match of ``value`` in ``text``."""
    low = text.lower()
    s = str(value).strip()
    num = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
    else:
        try:
            num = float(s.replace(",", "").replace("$", ""))
        except ValueError:
            num = None
    if num is not None:
        for m in re.finditer(r"\d[\d,]*\.?\d*", text):
            raw = m.group().rstrip(".").replace(",", "")
            try:
                if raw and abs(float(raw) - num) < 0.005:
                    return m.start(), m.end()
            except ValueError:
                continue
        return None
    i = low.find(s.lower())
    if i >= 0:
        return i, i + len(s)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) and is_grounded(s, text):
        y = low.find(s[:4])  # written date: anchor the snippet on the year
        return (y, y + 4) if y >= 0 else (0, 0)
    return None


def _snippet(text: str, span: tuple[int, int]) -> str:
    a, b = max(0, span[0] - _SNIPPET), min(len(text), span[1] + _SNIPPET)
    return ("…" if a else "") + re.sub(r"\s+", " ", text[a:b]).strip() + ("…" if b < len(text) else "")


def locate(fields: dict[str, Any], pages: list[dict[str, Any]]) -> dict[str, Any]:
    evidence: dict[str, Any] = {}
    missing, not_found = [], []
    for name, value in fields.items():
        if value is None or (isinstance(value, str) and not value.strip()):
            evidence[name] = {"found": False, "page": None, "snippet": None, "reason": "no value extracted"}
            missing.append(name)
            continue
        hit = None
        for p in pages:
            span = _span(value, p.get("text") or "")
            if span is not None:
                hit = {"found": True, "page": int(p["page"]), "snippet": _snippet(p["text"], span),
                       "start": span[0], "end": span[1]}
                if p.get("artifact_id"):
                    hit["artifact_id"] = p["artifact_id"]
                break
        if hit is None:
            hit = {"found": False, "page": None, "snippet": None, "reason": "value not present in the page text"}
            not_found.append(name)
        evidence[name] = hit
    return {"evidence": evidence, "missing": missing, "not_found": not_found}


class LocateEvidenceTool(Tool):
    name = "locate_evidence"
    description = "Find the page and snippet where each extracted value appears in a document's page texts."
    input_model = EvidenceInput
    output_model = EvidenceOutput
    timeout_ms = 2000

    def execute(self, input_data: dict[str, Any]) -> dict[str, Any]:
        return locate(input_data.get("fields") or {}, input_data["pages"])

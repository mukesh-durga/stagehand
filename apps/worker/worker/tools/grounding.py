"""field_grounding — deterministic check that extracted values appear in the source.

Small models often *invent* plausible values for fields that are absent from a
document (measured in docs/workflows/invoice-processing.md). Schema checks can't
catch that: the value is present and well-typed. This tool verifies each
extracted value against the source text, tolerating common formatting:

* numbers: 1250 matches "1250", "1,250", "1250.00", "1,250.00", "$1,250"
* ISO dates (YYYY-MM-DD): match the ISO string, or the year AND day AND month
  (as a number or English month name) all appearing in the text
* strings: case-insensitive substring

Read-only and pure: safe to retry and recompute.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from worker.tools.base import LenientModel, Tool

_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december"]


class GroundingInput(LenientModel):
    document: str = Field(min_length=1, max_length=20_000)
    fields: dict[str, Any] = Field(default_factory=dict)


class GroundingOutput(BaseModel):
    grounded: bool
    ungrounded: list[str]
    fields: dict[str, Any]
    document: str


def _number_grounded(value: float, text: str) -> bool:
    nums = {float(m.replace(",", "")) for m in re.findall(r"\d[\d,]*\.?\d*", text) if m.replace(",", "")}
    return any(abs(n - value) < 0.005 for n in nums)


def _date_grounded(value: str, text: str) -> bool:
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value.strip())
    if not m:
        return value.strip().lower() in text
    if value in text:
        return True
    year, month, day = m.group(1), int(m.group(2)), int(m.group(3))
    month_hit = _MONTHS[month - 1] in text or _MONTHS[month - 1][:3] in text
    day_hit = re.search(rf"(?<!\d){day}(?!\d)", text) is not None
    return year in text and month_hit and day_hit


def is_grounded(value: Any, document: str) -> bool:
    text = document.lower()
    if value is None or value == "":
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _number_grounded(float(value), text)
    s = str(value).strip()
    try:
        return _number_grounded(float(s.replace(",", "").replace("$", "")), text)
    except ValueError:
        pass
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return _date_grounded(s, text)
    return s.lower() in text


class FieldGroundingTool(Tool):
    name = "field_grounding"
    description = "Check that extracted field values literally appear in the source document."
    input_model = GroundingInput
    output_model = GroundingOutput
    timeout_ms = 2000

    def execute(self, input_data: dict[str, Any]) -> dict[str, Any]:
        doc = input_data["document"]
        fields = input_data.get("fields") or {}
        ungrounded = sorted(k for k, v in fields.items() if not is_grounded(v, doc))
        return {"grounded": not ungrounded and bool(fields), "ungrounded": ungrounded,
                "fields": fields, "document": doc}

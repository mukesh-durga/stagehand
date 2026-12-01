"""Read-only local data tools for dynamic agents (no network, no side effects).

* ``kb_search``    -- keyword search over a small bundled knowledge base.
* ``order_lookup`` -- status of an order in a bundled sample order table.

Both are deterministic and safe to retry or recompute (idempotency: natural).
They stand in for internal systems in demos and evaluations; they are not
integrations with any real product.
"""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from worker.tools.base import LenientModel, Tool

_DATA = Path(__file__).resolve().parent / "data"
_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "for", "of", "to", "and", "or", "in", "on", "our", "is", "what", "how", "my", "do", "i"}


@lru_cache(maxsize=1)
def _kb() -> list[dict[str, str]]:
    return json.loads((_DATA / "knowledge_base.json").read_text())


@lru_cache(maxsize=1)
def _orders() -> dict[str, dict[str, Any]]:
    return json.loads((_DATA / "orders.json").read_text())


def _stem(word: str) -> str:
    """Crude suffix stripping so "damaged"/"damage", "orders"/"order",
    "reported"/"report" match. Good enough for a 10-article mock corpus."""
    for suffix in ("ing", "ed", "es", "s", "e"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def _terms(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOP}


class KbSearchInput(LenientModel):
    query: str = Field(min_length=1, max_length=300)
    top_k: int = Field(default=2, ge=1, le=5)


class KbSearchOutput(BaseModel):
    query: str
    results: list[dict[str, Any]]


class KbSearchTool(Tool):
    name = "kb_search"
    description = "Search the internal knowledge base (policies, procedures). Returns the best-matching articles."
    input_model = KbSearchInput
    output_model = KbSearchOutput
    timeout_ms = 2000

    def execute(self, input_data: dict[str, Any]) -> dict[str, Any]:
        q = _terms(input_data["query"])
        docs = [(doc, _terms(doc["title"] + " " + doc["text"]), _terms(doc["title"])) for doc in _kb()]
        # IDF weighting: a term found in few articles ("damaged") outweighs one
        # found in many ("policy"); title matches count double.
        idf = {t: math.log((1 + len(docs)) / (1 + sum(t in d for _, d, _ in docs))) + 1 for t in q}
        scored = []
        for doc, d, title in docs:
            score = round(sum(idf[t] for t in q & d) + sum(idf[t] for t in q & title), 3)
            if score:
                scored.append((score, doc))
        scored.sort(key=lambda t: (-t[0], t[1]["id"]))
        top = [{"id": d["id"], "title": d["title"], "text": d["text"], "score": s}
               for s, d in scored[: int(input_data.get("top_k") or 2)]]
        return {"query": input_data["query"], "results": top}


class OrderLookupInput(LenientModel):
    order_id: str = Field(pattern=r"^[A-Z]-\d{4}$")


class OrderLookupOutput(BaseModel):
    order_id: str
    found: bool
    order: dict[str, Any] | None = None


class OrderLookupTool(Tool):
    name = "order_lookup"
    description = "Look up an order's status, carrier and ETA by order id (format A-1234)."
    input_model = OrderLookupInput
    output_model = OrderLookupOutput
    timeout_ms = 2000

    def execute(self, input_data: dict[str, Any]) -> dict[str, Any]:
        oid = input_data["order_id"]
        order = _orders().get(oid)
        return {"order_id": oid, "found": order is not None, "order": order}

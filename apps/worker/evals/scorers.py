"""Deterministic, reference-based scorers. Each returns (quality 0..1, format_ok, detail)."""

from __future__ import annotations

import json
import re
from typing import Any

from worker.tools.calculator import safe_eval

_NUM = re.compile(r"-?\d[\d,]*\.?\d*")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9_ ]+", " ", (text or "").lower()).strip()


def parse_json(text: str) -> Any:
    """First JSON object in the text (models sometimes wrap it in prose/fences)."""
    text = (text or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except ValueError:
            return None
    return None


def _to_float(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        m = _NUM.search(v)
        if m:
            try:
                return float(m.group().replace(",", ""))
            except ValueError:
                return None
    return None


def _close(a: float | None, b: float, tol: float = 0.01) -> bool:
    return a is not None and abs(a - b) <= max(tol, abs(b) * 1e-4)


def score_label(text: str, expected: str, meta: dict[str, Any]) -> tuple[float, bool, dict]:
    norm = _norm(text)
    labels = meta.get("labels") or [expected]
    exact = norm in labels
    found = next((lab for lab in sorted(labels, key=len, reverse=True) if re.search(rf"\b{lab}\b", norm)), None)
    return (1.0 if found == expected else 0.0), exact, {"predicted": found}


def score_number(text: str, expected: float, _meta: dict) -> tuple[float, bool, dict]:
    m = re.search(r"ANSWER:\s*\$?(-?[\d,]*\.?\d+)", text or "", re.I)
    if m:
        value, fmt = _to_float(m.group(1)), True
    else:
        nums = _NUM.findall(text or "")
        value, fmt = (_to_float(nums[-1]) if nums else None), False
    return (1.0 if _close(value, float(expected)) else 0.0), fmt, {"predicted": value}


def score_fields(text: str, expected: dict[str, Any], _meta: dict) -> tuple[float, bool, dict]:
    obj = parse_json(text)
    if not isinstance(obj, dict):
        return 0.0, False, {"error": "not json"}
    hits = {
        "name": _norm(str(obj.get("name", ""))) == _norm(expected["name"]),
        "date": str(obj.get("date", "")).strip() == expected["date"],
        "amount": _close(_to_float(obj.get("amount")), float(expected["amount"])),
    }
    return sum(hits.values()) / len(hits), True, {"fields": hits}


def score_tool_call(text: str, expected: float, _meta: dict) -> tuple[float, bool, dict]:
    obj = parse_json(text)
    if not isinstance(obj, dict):
        return 0.0, False, {"error": "not json"}
    tool_ok = obj.get("tool") == "calculator"
    expr = str((obj.get("arguments") or {}).get("expression", ""))
    try:
        value = float(safe_eval(expr)) if expr else None
    except Exception as exc:  # noqa: BLE001 - invalid expression scores 0
        return 0.0, tool_ok, {"error": f"calculator: {exc}", "expression": expr}
    ok = tool_ok and _close(value, float(expected))
    return (1.0 if ok else 0.0), tool_ok, {"expression": expr, "value": value}


_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def schema_valid(obj: Any, schema: dict[str, Any]) -> bool:
    """Strict validator for the JSON Schema subset the eval tasks use: type
    (object, array, string, integer, number, boolean, null), required,
    properties, additionalProperties: false, enum, items.

    Phase 19: before this, the scorer fell back to a key-only check whenever
    ``jsonschema`` was not installed, which it never is in the worker
    environment. Wrong types and values outside the enum passed."""
    if "enum" in schema and obj not in schema["enum"]:
        return False
    kind = schema.get("type")
    if kind == "integer":
        if not isinstance(obj, int) or isinstance(obj, bool):
            return False
    elif kind == "number":
        if not isinstance(obj, (int, float)) or isinstance(obj, bool):
            return False
    elif kind is not None and not isinstance(obj, _TYPES[kind]):
        return False
    if isinstance(obj, dict):
        props = schema.get("properties", {})
        if any(k not in obj for k in schema.get("required", [])):
            return False
        if schema.get("additionalProperties") is False and set(obj) - set(props):
            return False
        return all(schema_valid(v, props[k]) for k, v in obj.items() if k in props)
    if isinstance(obj, list) and "items" in schema:
        return all(schema_valid(v, schema["items"]) for v in obj)
    return True


def _schema_valid(obj: Any, schema: dict[str, Any]) -> bool:
    return schema_valid(obj, schema)


def score_json_record(text: str, expected: dict[str, Any], meta: dict) -> tuple[float, bool, dict]:
    obj = parse_json(text)
    if not isinstance(obj, dict):
        return 0.0, False, {"error": "not json"}
    valid = _schema_valid(obj, meta["schema"])
    checks = {
        "priority": obj.get("priority") == expected["priority"],
        "tags": sorted(map(str.lower, obj.get("tags") or [])) == expected["tags"],
        "estimate_hours": _close(_to_float(obj.get("estimate_hours")), float(expected["estimate_hours"])),
        "title": expected["title_contains"] in str(obj.get("title", "")).lower(),
    }
    fields = sum(checks.values()) / len(checks)
    return (fields if valid else fields * 0.5), valid, {"schema_valid": valid, "checks": checks}


def score_summary(text: str, expected: dict[str, Any], _meta: dict) -> tuple[float, bool, dict]:
    low = (text or "").lower()
    found = [k for k in expected["keywords"] if k.lower() in low]
    recall = len(found) / len(expected["keywords"])
    words = len((text or "").split())
    within = words <= expected["max_words"] * 1.2  # 20% tolerance
    return (recall if within else recall * 0.5), within, {"recall": recall, "words": words}


def score_workflow(output: Any, expected: float, _meta: dict) -> tuple[float, bool, dict]:
    """Output of the real engine run: the calculator tool's result."""
    value = None
    if isinstance(output, dict):
        value = _to_float((output.get("result") or {}).get("result"))
    return (1.0 if _close(value, float(expected)) else 0.0), value is not None, {"value": value}


SCORERS = {
    "label": score_label,
    "number": score_number,
    "fields": score_fields,
    "tool_call": score_tool_call,
    "json_record": score_json_record,
    "summary": score_summary,
    "workflow": score_workflow,
}

"""Safe, declarative branch conditions for router nodes (no eval, no regex).

Grammar (JSON):
    condition := {"all": [condition, ...]}
               | {"any": [condition, ...]}
               | {"not": condition}
               | {"field": "<dotted.path>", "op": "<op>", "value": <json>, "ci": <bool>}

Ops: eq, neq, gt, gte, lt, lte, in, not_in, contains, not_contains,
     starts_with, ends_with, exists, not_exists.

* ``field`` is a dotted path into the router's input (e.g. ``json.label`` or
  ``text``); list indexes are numeric segments. A missing path compares false
  (except ``not_exists``).
* ``ci`` makes string comparisons case-insensitive and whitespace-trimmed.
* Ordering ops (gt/gte/lt/lte) apply only when both sides are numbers
  (numeric strings are accepted); otherwise they are false.
* Limits: depth <= 5, <= 50 clauses, path <= 200 chars, values <= 2 KB.

This module is a copy of ``apps/worker/worker/engine/conditions.py`` (the API
and worker are separate deployables). Both copies are tested against
``infra/condition_vectors.json`` so they cannot drift silently.
"""

from __future__ import annotations

import json
import re
from typing import Any

OPS = {
    "eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains",
    "not_contains", "starts_with", "ends_with", "exists", "not_exists",
}
MAX_DEPTH = 5
MAX_CLAUSES = 50
MAX_VALUE_BYTES = 2000
_PATH = re.compile(r"^[A-Za-z0-9_\-]+(\.[A-Za-z0-9_\-]+)*$")
_MISSING = object()


class ConditionError(ValueError):
    """The condition is malformed (rejected at save time and at run time)."""


def validate(cond: Any) -> None:
    count = [0]
    _validate(cond, 0, count)


def _validate(cond: Any, depth: int, count: list[int]) -> None:
    if depth > MAX_DEPTH:
        raise ConditionError(f"condition nested deeper than {MAX_DEPTH}")
    count[0] += 1
    if count[0] > MAX_CLAUSES:
        raise ConditionError(f"condition has more than {MAX_CLAUSES} clauses")
    if not isinstance(cond, dict) or not cond:
        raise ConditionError("condition must be a non-empty object")
    if "all" in cond or "any" in cond:
        key = "all" if "all" in cond else "any"
        if set(cond) != {key} or not isinstance(cond[key], list) or not cond[key]:
            raise ConditionError(f"'{key}' must be the only key and hold a non-empty list")
        for sub in cond[key]:
            _validate(sub, depth + 1, count)
        return
    if "not" in cond:
        if set(cond) != {"not"}:
            raise ConditionError("'not' must be the only key")
        _validate(cond["not"], depth + 1, count)
        return
    allowed = {"field", "op", "value", "ci"}
    extra = set(cond) - allowed
    if extra:
        raise ConditionError(f"unknown keys: {sorted(extra)}")
    field, op = cond.get("field"), cond.get("op")
    if not isinstance(field, str) or len(field) > 200 or not _PATH.match(field):
        raise ConditionError(f"invalid field path: {field!r}")
    if op not in OPS:
        raise ConditionError(f"unknown op {op!r}; allowed: {sorted(OPS)}")
    if op in ("exists", "not_exists"):
        if "value" in cond:
            raise ConditionError(f"'{op}' takes no value")
    elif "value" not in cond:
        raise ConditionError(f"'{op}' requires a value")
    if len(json.dumps(cond.get("value"), default=str)) > MAX_VALUE_BYTES:
        raise ConditionError("condition value too large")
    if op in ("in", "not_in") and not isinstance(cond.get("value"), list):
        raise ConditionError(f"'{op}' requires a list value")
    if "ci" in cond and not isinstance(cond["ci"], bool):
        raise ConditionError("'ci' must be a boolean")


def resolve(data: Any, path: str) -> Any:
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return _MISSING
    return cur


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return None
    return None


def _norm(v: Any, ci: bool) -> Any:
    return v.strip().lower() if ci and isinstance(v, str) else v


def evaluate(cond: dict[str, Any], data: Any) -> bool:
    if "all" in cond:
        return all(evaluate(c, data) for c in cond["all"])
    if "any" in cond:
        return any(evaluate(c, data) for c in cond["any"])
    if "not" in cond:
        return not evaluate(cond["not"], data)
    op, ci = cond["op"], bool(cond.get("ci", False))
    actual = resolve(data, cond["field"])
    if op == "exists":
        return actual is not _MISSING and actual is not None
    if op == "not_exists":
        return actual is _MISSING or actual is None
    if actual is _MISSING:
        return False
    expected = cond["value"]
    if op in ("gt", "gte", "lt", "lte"):
        a, b = _num(actual), _num(expected)
        if a is None or b is None:
            return False
        return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
    a, b = _norm(actual, ci), _norm(expected, ci)
    if op == "eq":
        return a == b or (_num(a) is not None and _num(a) == _num(b))
    if op == "neq":
        return not (a == b or (_num(a) is not None and _num(a) == _num(b)))
    if op in ("in", "not_in"):
        hit = a in [_norm(x, ci) for x in b]
        return hit if op == "in" else not hit
    if op in ("contains", "not_contains"):
        if isinstance(a, str) and isinstance(b, str):
            hit = b in a
        elif isinstance(a, list):
            hit = b in [_norm(x, ci) for x in a]
        else:
            hit = False
        return hit if op == "contains" else not hit
    if op == "starts_with":
        return isinstance(a, str) and isinstance(b, str) and a.startswith(b)
    if op == "ends_with":
        return isinstance(a, str) and isinstance(b, str) and a.endswith(b)
    return False  # pragma: no cover - validate() rejects unknown ops

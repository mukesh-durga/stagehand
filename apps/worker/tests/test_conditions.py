"""Router condition DSL: shared vectors (also run by the API) + limits."""

import json
from pathlib import Path

import pytest

from worker.engine.conditions import ConditionError, evaluate, validate

VECTORS = json.loads((Path(__file__).resolve().parents[3] / "infra" / "condition_vectors.json").read_text())


@pytest.mark.parametrize("case", VECTORS["evaluate"], ids=lambda c: json.dumps(c["cond"])[:60])
def test_shared_evaluation_vectors(case):
    validate(case["cond"])
    assert evaluate(case["cond"], VECTORS["data"]) is case["expect"]


@pytest.mark.parametrize("case", VECTORS["invalid"], ids=lambda c: c["why"])
def test_shared_invalid_vectors(case):
    with pytest.raises(ConditionError):
        validate(case["cond"])


def test_clause_and_size_limits():
    many = {"any": [{"field": "a", "op": "exists"}] * 60}
    with pytest.raises(ConditionError):
        validate(many)
    with pytest.raises(ConditionError):
        validate({"field": "a", "op": "eq", "value": "x" * 3000})

"""Audit Q-1: usage rows the worker writes carry who pays for each call."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from worker.engine.trace import TraceEvent
from worker.usage import _build_events, charge_class


def _ev(kind: str, node: str, **meta) -> TraceEvent:
    return TraceEvent(event_id=uuid.uuid4().hex, run_id="r", workflow_id="w", workflow_version_id="v",
                      node_id=node, event_type=kind, status="ok", timestamp=datetime.now(timezone.utc),
                      input_tokens=10, output_tokens=5, estimated_cost_usd=0.001, metadata_json=meta)


def test_worker_usage_rows_are_classified() -> None:
    run = SimpleNamespace(id=uuid.uuid4(), workflow_id=uuid.uuid4(), workflow_version_id=uuid.uuid4(),
                          estimated_cost_usd=None, total_input_tokens=0, total_output_tokens=0)
    events = [
        _ev("model_called", "a"), _ev("model_completed", "a", cost_source="local_compute", usage_source="provider"),
        _ev("model_called", "b", provider_kind="byok_openai"), _ev("model_completed", "b", cost_source="price_table"),
        _ev("model_called", "c", provider_kind="byok_local"), _ev("model_completed", "c", cost_source="price_table"),
        _ev("model_called", "d"), _ev("model_completed", "d", cost_source="price_table"),
        _ev("model_called", "e"), _ev("model_completed", "e", cost_source="simulated"),
    ]
    rows = [r for r in _build_events(run, events) if r.event_type == "model_usage"]
    assert [r.metadata_json["charge_class"] for r in rows] == [
        "local_free", "your_provider", "local_free", "platform_provider", "simulated"]
    assert rows[1].metadata_json["provider_kind"] == "byok_openai"


@pytest.mark.parametrize("source,kind", [(s, k) for s in ("simulated", "local_compute", "price_table", None, "x")
                                         for k in (None, "byok_openai", "byok_local")])
def test_worker_and_api_classify_the_same_way(source, kind) -> None:
    """The API copy (apps/api/app/services/usage_service.py) must agree."""
    import ast

    api = Path(__file__).resolve().parents[2] / "api/app/services/usage_service.py"
    tree = ast.parse(api.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "charge_class")
    ns: dict = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(api), "exec"), ns)  # noqa: S102 - our own source
    assert ns["charge_class"](source, kind) == charge_class(source, kind)

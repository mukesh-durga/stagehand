"""Regressions for defects found in the final debugging pass (2026-12-02)."""

from datetime import datetime, timezone

import pytest

from app.schemas.trace import TraceEventResponse
from app.schemas.workflow import WorkflowGraph
from app.services.exceptions import GraphValidationError
from app.services.graph_validation import validate_graph


def _event(ts: datetime) -> TraceEventResponse:
    return TraceEventResponse(event_id="e", run_id="r", workflow_id="w", workflow_version_id="v",
                              event_type="node_started", status="running", timestamp=ts)


def test_trace_timestamps_are_fixed_width():
    # Pydantic used to drop a zero fraction ("...:07Z"), so string order put that
    # event after "...:06.988000Z" events.
    whole = _event(datetime(2026, 12, 2, 23, 33, 7, tzinfo=timezone.utc)).model_dump(mode="json")["timestamp"]
    frac = _event(datetime(2026, 12, 2, 23, 33, 6, 988000, tzinfo=timezone.utc)).model_dump(mode="json")["timestamp"]
    assert whole == "2026-12-02T23:33:07.000000Z"
    assert frac == "2026-12-02T23:33:06.988000Z"
    assert frac < whole


def test_naive_trace_timestamps_are_treated_as_utc():
    ts = _event(datetime(2026, 12, 2, 23, 33, 7, 5)).model_dump(mode="json")["timestamp"]
    assert ts == "2026-12-02T23:33:07.000005Z"


def _agent_graph(**cfg) -> WorkflowGraph:
    return WorkflowGraph.model_validate({
        "nodes": [
            {"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
            {"id": "a", "type": "agent", "position": {"x": 1, "y": 0}, "config": cfg},
            {"id": "out", "type": "output", "position": {"x": 2, "y": 0}, "config": {}},
        ],
        "edges": [{"id": "1", "source": "in", "target": "a"}, {"id": "2", "source": "a", "target": "out"}],
    })


@pytest.mark.parametrize("name", ["qwen2.5:3b", "llama3.2:3b", "gpt-4o-mini", "org/model:tag", "strong"])
def test_agent_can_pin_a_model_by_name(name):
    validate_graph(_agent_graph(model=name, fallbackModel=name))


@pytest.mark.parametrize("name", ["", None])
def test_blank_model_means_use_the_policy(name):
    validate_graph(_agent_graph(model=name))


@pytest.mark.parametrize("bad", ["qwen 3b", "../etc/passwd", ":3b", "x" * 101, 7, ["qwen2.5:3b"]])
def test_agent_model_names_are_validated(bad):
    with pytest.raises(GraphValidationError):
        validate_graph(_agent_graph(model=bad))
    with pytest.raises(GraphValidationError):
        validate_graph(_agent_graph(fallbackModel=bad))

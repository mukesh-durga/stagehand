"""The Phase 24 load harness: its workloads are valid graphs and its statistics are right."""

import importlib.util
import sys
from pathlib import Path

import pytest

from worker.engine.workflow_validator import validate_graph

_PATH = Path(__file__).resolve().parents[1] / "benchmarks" / "soak.py"
_spec = importlib.util.spec_from_file_location("soak", _PATH)
soak = importlib.util.module_from_spec(_spec)
sys.modules["soak"] = soak
_spec.loader.exec_module(soak)


@pytest.mark.parametrize("kind", ["short", "long", "large", "parallel", "side_effect", "storm"])
def test_every_workload_is_a_valid_workflow(kind: str) -> None:
    validate_graph(soak.graph(kind))


def test_every_experiment_mix_uses_known_workloads() -> None:
    for exp in soak.EXPERIMENTS.values():
        for kind in exp.mix:
            soak.graph(kind)
        assert abs(sum(exp.mix.values()) - 1.0) < 1e-9


def test_percentiles_interpolate() -> None:
    values = list(range(1, 101))  # 1..100
    assert soak.pct(values, 0.5) == 50.5
    assert soak.pct(values, 0.99) == 99.0
    assert soak.pct([], 0.5) is None
    assert soak.dist([5.0])["p99"] == 5.0


def test_memory_slope_is_per_minute_and_needs_enough_points() -> None:
    assert soak.slope_per_min([(t, 100 + 0.5 * t) for t in range(60)]) == 30.0
    assert soak.slope_per_min([(t, 7.0) for t in range(60)]) == 0.0
    assert soak.slope_per_min([(0, 1.0), (1, 2.0)]) is None


def test_waits_are_aggregated_across_samples() -> None:
    rows = [
        {"pg_waiting": [["Lock:advisory", "SELECT pg_advisory_xact_lock(1)", 3]]},
        {"pg_waiting": [["Lock:advisory", "SELECT pg_advisory_xact_lock(1)", 2], ["IO:WALWrite", "COMMIT", 1]]},
        {},
    ]
    top = soak._top_waits(rows)
    assert top[0] == {"wait": "Lock:advisory", "statement": "SELECT pg_advisory_xact_lock(1)", "session_samples": 5}
    assert top[1]["session_samples"] == 1

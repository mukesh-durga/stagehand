"""Tests for the eval harness (Milestone 14)."""

import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_trace_store
from app.db.clickhouse import TRACE_COLUMNS
from app.db.models.run import WorkflowRun
from app.db.models.workflow import Workflow, WorkflowVersion
from app.main import app


class FakeTraceStore:
    def __init__(self, by_run: dict[str, list[tuple[Any, ...]]] | None = None):
        self.by_run = by_run or {}

    def ensure_ready(self) -> None:
        pass

    def get_events_by_run_id(self, run_id: Any) -> list[tuple[Any, ...]]:
        return self.by_run.get(str(run_id), [])

    def insert_event(self, event: Any) -> None:
        pass

    def insert_events(self, events: list[Any]) -> None:
        pass


@pytest.fixture(autouse=True)
def _ch():
    app.dependency_overrides[get_trace_store] = lambda: FakeTraceStore()
    yield
    app.dependency_overrides.pop(get_trace_store, None)


def _use_ch(by_run: dict[str, list[tuple[Any, ...]]]) -> None:
    app.dependency_overrides[get_trace_store] = lambda: FakeTraceStore(by_run)


def _make_run(db_session, **fields: Any) -> WorkflowRun:
    wf = Workflow(name="t", owner_id=db_session.info.get("test_user_id"))
    db_session.add(wf)
    db_session.flush()
    version = WorkflowVersion(
        workflow_id=wf.id, version_number=1, graph_json={"nodes": [], "edges": []}
    )
    db_session.add(version)
    db_session.flush()
    run = WorkflowRun(
        workflow_id=wf.id,
        workflow_version_id=version.id,
        status=fields.pop("status", "completed"),
        input_json=fields.pop("input_json", {}),
        **fields,
    )
    db_session.add(run)
    db_session.flush()
    return run


def _tool_row(run_id, tool_name) -> tuple[Any, ...]:
    values = {c: "" for c in TRACE_COLUMNS}
    values.update(
        {
            "event_id": str(uuid.uuid4()),
            "run_id": str(run_id),
            "node_id": "t1",
            "event_type": "tool_completed",
            "status": "success",
            "timestamp": datetime.now(timezone.utc),
            "latency_ms": 1,
            "input_tokens": 0,
            "output_tokens": 0,
            "estimated_cost_usd": 0.0,
            "retry_count": 0,
            "tool_name": tool_name,
            "metadata_json": "{}",
        }
    )
    return tuple(values[c] for c in TRACE_COLUMNS)


def _eval(client, run_id, payload):
    return client.post(f"/runs/{run_id}/eval", json=payload)


def test_eval_missing_run_404(client: TestClient) -> None:
    assert _eval(client, uuid.uuid4(), {}).status_code == 404


def test_eval_completed_run_default_types(client: TestClient, db_session) -> None:
    run = _make_run(db_session, total_latency_ms=100, output_json={"x": 1})
    resp = _eval(client, run.id, {})
    assert resp.status_code == 201
    types = sorted(r["eval_type"] for r in resp.json())
    # No reference given: only resource evals; no fabricated quality score.
    assert types == ["cost", "latency"]


def test_eval_defaults_add_reference_evaluators(client: TestClient, db_session) -> None:
    run = _make_run(db_session, total_latency_ms=100, output_json={"text": "Positive."})
    types = sorted(r["eval_type"] for r in _eval(client, run.id, {"expected_label": "positive"}).json())
    assert types == ["classification", "cost", "latency"]


def test_eval_failed_run_creates_results(client: TestClient, db_session) -> None:
    run = _make_run(db_session, status="failed", error_message="boom")
    resp = _eval(client, run.id, {"eval_types": ["latency", "cost"]})
    assert resp.status_code == 201
    assert len(resp.json()) == 2


def test_eval_queued_run_409(client: TestClient, db_session) -> None:
    run = _make_run(db_session, status="queued")
    assert _eval(client, run.id, {}).status_code == 409


def test_exact_match_pass_and_fail(client: TestClient, db_session) -> None:
    run = _make_run(db_session, output_json={"a": 1})
    ok = _eval(client, run.id, {"eval_types": ["exact_match"], "expected_output": {"a": 1}}).json()[0]
    assert ok["success_score"] == 1.0 and ok["passed"] is True
    bad = _eval(client, run.id, {"eval_types": ["exact_match"], "expected_output": {"a": 2}}).json()[0]
    assert bad["success_score"] == 0.0 and bad["passed"] is False


def test_json_schema_pass_and_fail(client: TestClient, db_session) -> None:
    schema = {"type": "object", "required": ["x"], "properties": {"x": {"type": "integer"}}}
    good = _make_run(db_session, output_json={"x": 5})
    r1 = _eval(client, good.id, {"eval_types": ["json_schema"], "expected_schema": schema}).json()[0]
    assert r1["passed"] is True
    bad = _make_run(db_session, output_json={"y": 5})
    r2 = _eval(client, bad.id, {"eval_types": ["json_schema"], "expected_schema": schema}).json()[0]
    assert r2["passed"] is False


def test_tool_usage_detects_and_fails(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    _use_ch({str(run.id): [_tool_row(run.id, "calculator")]})
    ok = _eval(client, run.id, {"eval_types": ["tool_usage"], "expected_tools": ["calculator"]}).json()[0]
    assert ok["passed"] is True
    assert ok["tool_correctness_score"] == 1.0

    miss = _eval(client, run.id, {"eval_types": ["tool_usage"], "expected_tools": ["mock_search"]}).json()[0]
    assert miss["passed"] is False
    assert miss["success_score"] == 0.0


def test_latency_eval(client: TestClient, db_session) -> None:
    fast = _make_run(db_session, total_latency_ms=100)
    r = _eval(client, fast.id, {"eval_types": ["latency"], "max_latency_ms": 5000}).json()[0]
    assert r["latency_score"] == 1.0 and r["passed"] is True

    slow = _make_run(db_session, total_latency_ms=10000)
    r2 = _eval(client, slow.id, {"eval_types": ["latency"], "max_latency_ms": 5000}).json()[0]
    assert r2["passed"] is False and r2["latency_score"] < 1.0


def test_cost_eval(client: TestClient, db_session) -> None:
    run = _make_run(db_session, estimated_cost_usd=0.0)
    r = _eval(client, run.id, {"eval_types": ["cost"], "max_cost_usd": 0.05}).json()[0]
    assert r["cost_score"] == 1.0 and r["passed"] is True


def test_llm_as_judge_requires_configuration(client: TestClient, db_session) -> None:
    """Without JUDGE_MODEL the judge is refused, never faked."""
    run = _make_run(db_session, status="completed", output_json={"text": "hi"})
    resp = _eval(client, run.id, {"eval_types": ["llm_as_judge"]})
    assert resp.status_code == 409
    assert "JUDGE_MODEL" in resp.json()["detail"]


def test_llm_as_judge_normalizes_and_reports_consistency(client: TestClient, db_session, monkeypatch) -> None:
    from app.config import Settings
    from app.services import judge

    monkeypatch.setattr(judge, "get_settings", lambda: Settings(judge_model="local-judge"))
    calls = iter([{"score": 5, "reason": "correct"}, {"score": 4, "reason": "minor gap"}])
    monkeypatch.setattr(judge, "_call", lambda *a, **k: next(calls))
    run = _make_run(db_session, status="completed", output_json={"text": "Paris"})
    r = _eval(client, run.id, {"eval_types": ["llm_as_judge"]}).json()[0]
    assert r["quality_score"] == 0.875  # mean(5, 4) = 4.5 -> (4.5 - 1) / 4
    assert r["metadata_json"]["scores"] == [5, 4]
    assert r["metadata_json"]["spread"] == 1
    assert r["metadata_json"]["model"] == "local-judge"


def test_judge_unreachable_is_503(client: TestClient, db_session, monkeypatch) -> None:
    from app.config import Settings
    from app.services import judge

    monkeypatch.setattr(judge, "get_settings", lambda: Settings(judge_model="m", ollama_base_url="http://127.0.0.1:9", judge_timeout_s=1))
    run = _make_run(db_session, status="completed", output_json={"text": "x"})
    assert _eval(client, run.id, {"eval_types": ["llm_as_judge"]}).status_code == 503


def test_normalized_match(client: TestClient, db_session) -> None:
    run = _make_run(db_session, output_json={"text": "  The answer: 42! "})
    ok = _eval(client, run.id, {"eval_types": ["normalized_match"], "expected_output": "the answer 42"}).json()[0]
    assert ok["quality_score"] == 1.0
    bad = _eval(client, run.id, {"eval_types": ["normalized_match"], "expected_output": "41"}).json()[0]
    assert bad["quality_score"] == 0.0


def test_classification_extracts_label(client: TestClient, db_session) -> None:
    run = _make_run(db_session, output_json={"text": "I think this is NEGATIVE overall."})
    r = _eval(client, run.id, {"eval_types": ["classification"], "expected_label": "negative",
                               "labels": ["positive", "negative", "neutral"]}).json()[0]
    assert r["quality_score"] == 1.0
    assert r["format_score"] == 0.0  # not a bare label
    assert r["metadata_json"]["predicted"] == "negative"


def test_field_accuracy_uses_structured_output(client: TestClient, db_session) -> None:
    run = _make_run(db_session, output_json={"json": {"name": "Ana Silva", "amount": "1,250.00", "date": "2026-03-01"}})
    r = _eval(client, run.id, {"eval_types": ["field_accuracy"], "expected_fields": {
        "name": "ana silva", "amount": 1250, "date": "2026-03-02"}}).json()[0]
    assert r["quality_score"] == round(2 / 3, 4)
    assert r["metadata_json"]["fields"] == {"name": True, "amount": True, "date": False}


def test_unknown_eval_type_400(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    assert _eval(client, run.id, {"eval_types": ["bogus"]}).status_code == 400


def test_list_evals_returns_stored(client: TestClient, db_session) -> None:
    run = _make_run(db_session, total_latency_ms=100)
    _eval(client, run.id, {"eval_types": ["latency", "cost"]})
    resp = client.get(f"/runs/{run.id}/evals")
    assert resp.status_code == 200
    assert {r["eval_type"] for r in resp.json()} == {"latency", "cost"}


def test_classification_matches_underscored_labels(client: TestClient, db_session) -> None:
    """Regression: underscores in labels must survive normalization (found by online validation)."""
    run = _make_run(db_session, output_json={"text": "mock_create_ticket"})
    labels = ["calculator", "mock_search", "mock_create_ticket", "mock_send_notification"]
    r = _eval(client, run.id, {"eval_types": ["classification"],
                               "expected_label": "mock_create_ticket", "labels": labels}).json()[0]
    assert r["quality_score"] == 1.0 and r["format_score"] == 1.0


# --- Phase 19 evaluators ---------------------------------------------------------------


def test_tool_sequence_checks_order_and_unnecessary_calls(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    _use_ch({str(run.id): [_tool_row(run.id, "order_lookup"), _tool_row(run.id, "calculator")]})
    ok = _eval(client, run.id, {"eval_types": ["tool_sequence"],
                                "expected_tools": ["order_lookup", "calculator"]}).json()[0]
    assert ok["passed"] and ok["metadata_json"]["in_order"]
    wrong = _eval(client, run.id, {"eval_types": ["tool_sequence"],
                                   "expected_tools": ["calculator", "order_lookup"]}).json()[0]
    assert not wrong["passed"] and not wrong["metadata_json"]["in_order"]
    extra = _eval(client, run.id, {"eval_types": ["tool_sequence"], "expected_tools": ["order_lookup"]}).json()[0]
    assert not extra["passed"] and extra["metadata_json"]["unnecessary_calls"] == 1


def test_keyword_coverage_matches_the_offline_summary_scorer(client: TestClient, db_session) -> None:
    text = "Revenue grew 12 percent thanks to the subscription tier."
    run = _make_run(db_session, output_json={"text": text})
    body = {"eval_types": ["keyword_coverage"], "expected_keywords": ["revenue", "12", "subscription", "currency"],
            "max_words": 40}
    r = _eval(client, run.id, body).json()[0]
    assert r["quality_score"] == 0.75 and r["metadata_json"]["missing"] == ["currency"]
    long = _make_run(db_session, output_json={"text": text + " filler" * 60})
    assert _eval(client, long.id, body).json()[0]["quality_score"] == 0.375  # over 1.2 x the limit: halved


def test_grounding_fails_an_invented_number(client: TestClient, db_session) -> None:
    ctx = "The offsite is in Lisbon from October 14 to 16; the budget is 18,500 euros."
    good = _make_run(db_session, output_json={"text": "Lisbon, October 14 to 16."})
    bad = _make_run(db_session, output_json={"text": "Lisbon, October 14 to 16, budget 20,000 euros."})
    body = {"expected_keywords": ["lisbon", "14", "16"], "context": ctx}
    g = [r for r in _eval(client, good.id, body).json() if r["eval_type"] == "grounding"][0]
    b = [r for r in _eval(client, bad.id, body).json() if r["eval_type"] == "grounding"][0]
    assert g["passed"] and g["quality_score"] == 1.0
    assert not b["passed"] and b["metadata_json"]["unsupported_numbers"] == ["20000"]


def test_llm_as_judge_counts_against_the_hosted_quota(client: TestClient, db_session, monkeypatch) -> None:
    """Audit Q-3: the judge runs on the hosted model, so it uses the daily
    inference quota; when that is used up the eval is refused (429), not run."""
    from app.config import Settings, get_settings
    from app.services import judge

    s = get_settings()
    monkeypatch.setattr(s, "judge_model", "local-judge")
    monkeypatch.setattr(judge, "get_settings", lambda: Settings(judge_model="local-judge"))
    calls: list[int] = []
    monkeypatch.setattr(judge, "_call", lambda *a, **k: calls.append(1) or {"score": 5, "reason": "ok"})
    monkeypatch.setattr(s, "quota_enabled", True)
    monkeypatch.setattr(s, "quota_user_inference_requests", 3)
    run = _make_run(db_session, status="completed", output_json={"text": "Paris"})
    assert _eval(client, run.id, {"eval_types": ["llm_as_judge"]}).status_code == 201  # uses 2 of 3
    refused = _eval(client, run.id, {"eval_types": ["llm_as_judge"]})
    assert refused.status_code == 429 and len(calls) == 2

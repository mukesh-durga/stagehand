"""Phase 45b: quotas enforced on model calls, media processing and whole runs."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from worker import quota_ledger as ledger
from worker.ai import capabilities as caps
from worker.ai.providers.mock_provider import MockModelProvider
from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.nodes.agent_node import AgentNode
from worker.engine.nodes.vision_node import VisionNode
from worker.engine.orchestrator import execute_run
from worker.engine.trace_emitter import TraceEmitter
from worker.models import Workflow
from worker.quotas import QuotaExceededError, RunQuota
from worker.media import samples
from tests.conftest import agent_graph
from tests.multimodal_support import make_owner, store_artifact, use_session


@pytest.fixture
def quotas_on(monkeypatch, db_session):
    s = get_settings()
    monkeypatch.setattr(s, "quota_enabled", True)
    use_session(monkeypatch, db_session)
    return s


@pytest.fixture(autouse=True)
def _registry():
    yield
    caps.set_registry_for_tests(None)


def _ctx(owner, quota, input_=None):
    ctx = ExecutionContext(run_id=str(uuid.uuid4()), workflow_id="w", workflow_version_id="v",
                           input=input_ or {"q": "hi"}, run_config={}, max_steps=25, max_runtime_seconds=120,
                           max_cost_usd=0.5, emitter=TraceEmitter("r", "w", "v"), owner_id=str(owner), quota=quota)
    ctx.budget.quota = quota
    return ctx


def _mine(db, owner, metric):
    return ledger.usage(db, f"user:{owner}").get(metric, {"used": 0, "reserved": 0})


def test_model_calls_reserve_then_settle_actual_tokens(db_session, quotas_on):
    owner = make_owner(db_session)
    q = RunQuota.for_owner(owner, "user", uuid.uuid4())
    ctx = _ctx(owner, q)
    AgentNode().execute({"id": "a", "type": "agent", "config": {"modelPolicy": "cheap"}}, ctx, ctx.input)
    done = [e for e in ctx.emitter.events if e.event_type == "model_completed"][0]
    assert _mine(db_session, owner, "inference_requests") == {"used": 1, "reserved": 0}
    assert _mine(db_session, owner, "tokens") == {"used": done.input_tokens + done.output_tokens, "reserved": 0}


def test_exhausted_quota_stops_the_call_before_the_provider(db_session, quotas_on, monkeypatch):
    owner = make_owner(db_session)
    monkeypatch.setattr(quotas_on, "quota_user_tokens", 50)  # less than one call's worst case
    calls = []
    real = MockModelProvider.generate
    monkeypatch.setattr(MockModelProvider, "generate", lambda self, **kw: calls.append(1) or real(self, **kw))
    ctx = _ctx(owner, RunQuota.for_owner(owner, "user", uuid.uuid4()))
    with pytest.raises(QuotaExceededError) as err:
        AgentNode().execute({"id": "a", "type": "agent", "config": {"modelPolicy": "cheap", "maxTokens": 256,
                                                                     "fallbackModel": "strong"}}, ctx, ctx.input)
    assert calls == [] and err.value.metric == "tokens" and "00:00 UTC" in str(err.value)
    # Nothing is left reserved and the run budget reservation was released.
    assert _mine(db_session, owner, "tokens")["reserved"] == 0
    assert _mine(db_session, owner, "inference_requests")["reserved"] == 0
    assert ctx.budget.snapshot().as_dict()["reserved_tokens"] == 0


def test_retries_count_each_attempt(db_session, quotas_on):
    owner = make_owner(db_session)
    ctx = _ctx(owner, RunQuota.for_owner(owner, "user", uuid.uuid4()))
    AgentNode().execute({"id": "a", "type": "agent", "config": {"modelPolicy": "cheap", "failTimes": 1,
                                                                 "maxRetries": 2}}, ctx, ctx.input)
    assert _mine(db_session, owner, "inference_requests")["used"] == 2  # the failed attempt counts
    done = [e for e in ctx.emitter.events if e.event_type == "model_completed"][0]
    assert _mine(db_session, owner, "tokens")["used"] == done.input_tokens + done.output_tokens  # tokens: success only


def test_admins_skip_user_limits_not_the_platform_budget(db_session, quotas_on, monkeypatch):
    owner = make_owner(db_session)
    monkeypatch.setattr(quotas_on, "quota_user_inference_requests", 0)
    ctx = _ctx(owner, RunQuota.for_owner(owner, "admin", uuid.uuid4()))
    AgentNode().execute({"id": "a", "type": "agent", "config": {"modelPolicy": "cheap"}}, ctx, ctx.input)
    used = ledger.usage(db_session, "global")["inference_requests"]["used"]
    monkeypatch.setattr(quotas_on, "quota_global_inference_requests", used)
    with pytest.raises(QuotaExceededError) as err:
        AgentNode().execute({"id": "b", "type": "agent", "config": {"modelPolicy": "cheap"}}, ctx, ctx.input)
    assert err.value.scope == "global"


def test_vision_requests_and_rendered_pages_are_counted(db_session, quotas_on, monkeypatch, tmp_path):
    monkeypatch.setattr(quotas_on, "artifact_store_dir", str(tmp_path))
    owner = make_owner(db_session)
    pdf = store_artifact(db_session, tmp_path, owner, samples.text_pdf([["a"], ["b"]]), kind="document",
                         media_type="application/pdf", metadata={"page_count": 2})
    ctx = _ctx(owner, RunQuota.for_owner(owner, "user", uuid.uuid4()), {"artifacts": {"doc": pdf}})

    class Loading(MockModelProvider):
        def generate(self, *, image_loader=None, messages=None, **kw):
            from worker.ai.content import parse_parts, ImagePart
            for p in parse_parts(messages[0]["content"]):
                if isinstance(p, ImagePart):
                    image_loader(p)
            return super().generate(messages=messages, **kw)
    monkeypatch.setattr("worker.engine.nodes.media_common.get_provider", lambda s=None: Loading())
    VisionNode().execute({"id": "v", "type": "vision", "config": {}}, ctx, ctx.input)
    assert _mine(db_session, owner, "vision_requests")["used"] == 1
    assert _mine(db_session, owner, "document_pages")["used"] == 2


def test_open_reservations_are_charged_when_the_run_settles(db_session, quotas_on):
    owner = make_owner(db_session)
    run_id = uuid.uuid4()
    q = RunQuota.for_owner(owner, "user", run_id)
    held = q.before_call(MockModelProvider(), reserve_tokens=300, reserve_cost_usd=0.0, vision=False)
    assert _mine(db_session, owner, "tokens")["reserved"] == 300  # a worker died here
    assert q.settle_run() == 2 and held.ids
    assert _mine(db_session, owner, "tokens") == {"used": 300, "reserved": 0}


def test_byok_calls_use_the_credentials_spend_limit_not_platform_quota(db_session, quotas_on):
    owner = make_owner(db_session)
    q = RunQuota.for_owner(owner, "user", uuid.uuid4())

    class Byok:
        kind = "byok_openai"

        class info:  # noqa: N801
            id = "cred-1"
            daily_spend_limit_usd = 0.01
    held = q.before_call(Byok(), reserve_tokens=900, reserve_cost_usd=0.008, vision=False)
    q.after_call(held, tokens=100, cost_usd=0.004)
    assert ledger.usage(db_session, "credential:cred-1")["byok_spend_microusd"]["used"] == 4000
    assert _mine(db_session, owner, "inference_requests")["used"] == 0
    with pytest.raises(QuotaExceededError) as err:
        q.before_call(Byok(), reserve_tokens=900, reserve_cost_usd=0.008, vision=False)
    assert err.value.scope == "credential:cred-1" and "spend limit you set" in str(err.value)


def test_a_run_that_hits_its_quota_ends_as_quota_exceeded(db_session, quotas_on, make_run, monkeypatch):
    owner = make_owner(db_session)
    monkeypatch.setattr(quotas_on, "quota_user_inference_requests", 0)
    run = make_run(agent_graph(), input_json={"query": "hi"})
    db_session.get(Workflow, run.workflow_id).owner_id = owner
    db_session.flush()
    execute_run(db_session, run)
    assert run.status == "failed" and run.termination_reason == "quota_exceeded"
    assert "00:00 UTC" in (run.error_message or "")
    assert db_session.execute(text("SELECT count(*) FROM quota_reservations WHERE run_id = :r AND state = "
                                   "'reserved'"), {"r": str(run.id)}).scalar() == 0


def test_refused_calls_and_processing_failures_are_charged_fairly(db_session, quotas_on, monkeypatch):
    """Audit Q-10: a refused call costs nothing, not even a request.
    Audit Q-2: processing that ran and timed out is charged; a missing program is not."""
    from worker.media.proc import ProcessorError, ProcessorUnavailableError

    owner = make_owner(db_session)
    monkeypatch.setattr(quotas_on, "quota_user_tokens", 50)
    quota = RunQuota.for_owner(owner, "user", uuid.uuid4())
    with pytest.raises(QuotaExceededError):
        quota.before_call(MockModelProvider(), reserve_tokens=500, reserve_cost_usd=0.0, vision=False)
    assert _mine(db_session, owner, "inference_requests")["used"] == 0

    with pytest.raises(ProcessorError):
        with quota.processing("audio_seconds", 120):
            raise ProcessorError("whisper exceeded 300 s")
    assert _mine(db_session, owner, "audio_seconds")["used"] == 120
    with pytest.raises(ProcessorUnavailableError):
        with quota.processing("audio_seconds", 60):
            raise ProcessorUnavailableError("whisper-cli is not installed")
    audio = _mine(db_session, owner, "audio_seconds")
    assert audio["used"] == 120 and audio["reserved"] == 0


def test_spend_limit_still_applies_when_hosted_quotas_are_off(db_session, monkeypatch):
    """Audit B-3: QUOTA_ENABLED=false used to disable the per-key spend limit too."""
    monkeypatch.setattr(get_settings(), "quota_enabled", False)
    owner = make_owner(db_session)
    quota = RunQuota.for_owner(owner, "user", uuid.uuid4())
    assert quota is not None and not quota.hosted

    class Info:
        id = str(uuid.uuid4())
        daily_spend_limit_usd = 0.01

    class Byok:
        kind = "byok_openai"
        info = Info()

    with pytest.raises(QuotaExceededError):
        quota.before_call(Byok(), reserve_tokens=100, reserve_cost_usd=0.05, vision=False)
    # Hosted metrics are not counted while quotas are off.
    assert quota.before_call(MockModelProvider(), reserve_tokens=10**9, reserve_cost_usd=0.0, vision=True).ids == {}


def test_free_deployments_refuse_a_platform_paid_key():
    """Audit Q-12."""
    from worker.config import Settings, check_free_tier_safety

    with pytest.raises(RuntimeError, match="billed to the platform"):
        check_free_tier_safety(Settings(quota_enabled=True, model_provider="auto", openai_api_key="sk-x" * 6))
    assert check_free_tier_safety(Settings(quota_enabled=True, model_provider="ollama")) == []
    assert check_free_tier_safety(Settings(quota_enabled=False, model_provider="openai", openai_api_key="k")) == []
    ok = Settings(quota_enabled=True, model_provider="openai", openai_api_key="k", allow_platform_paid_inference=True)
    assert check_free_tier_safety(ok) == []
    assert "loopback" in check_free_tier_safety(Settings(quota_enabled=True, model_provider="ollama",
                                                         byok_allow_loopback_endpoints=True))[0].lower()

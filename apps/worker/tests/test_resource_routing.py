"""Phase 45c: capability- and resource-aware routing.

Hosted models come from the capability registry; personal keys from the
owner's credentials, served by the local provider emulator in test_byok.
"""

from __future__ import annotations

import uuid

import pytest

from worker import quota_ledger as ledger
from worker.ai import capabilities as caps
from worker.ai.capability_router import CapabilityError
from worker.ai.providers import byok
from worker.ai.providers.base import ModelResponse
from worker.ai.providers.ollama_provider import ModelNotAvailableError
from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.nodes import media_common
from worker.engine.nodes.agent_node import AgentNode
from worker.engine.nodes.retrieve_node import RetrieveNode
from worker.engine.nodes.vision_node import VisionNode
from worker.engine.trace_emitter import TraceEmitter
from worker.media import samples
from worker.models import ProviderCredential
from worker.quotas import QuotaExceededError, RunQuota
from worker.security import sealedbox
from tests.multimodal_support import make_owner, store_artifact, use_session
from tests.test_byok import KEY, FakeProviders  # noqa: F401 - fixtures below reuse them


@pytest.fixture
def fake():
    f = FakeProviders()
    yield f
    f.server.shutdown()


@pytest.fixture
def env(db_session, monkeypatch, fake, tmp_path):
    use_session(monkeypatch, db_session)
    s = get_settings()
    private, public = sealedbox.generate_keypair()
    monkeypatch.setattr(s, "credential_private_key", private)
    monkeypatch.setattr(s, "artifact_store_dir", str(tmp_path))
    monkeypatch.setitem(byok.OFFICIAL_BASE, "openai", f"{fake.url}/openai/v1")
    return {"db": db_session, "public": public, "root": tmp_path, "settings": s}


@pytest.fixture(autouse=True)
def _registry():
    yield
    caps.set_registry_for_tests(None)


def _cred(env, owner, *, auto_route=False, models=None, probes=None):
    cid = uuid.uuid4()
    env["db"].add(ProviderCredential(
        id=cid, owner_id=owner, provider="openai", label=f"key-{cid.hex[:4]}", key_id="k", status="active",
        ciphertext=sealedbox.seal(KEY, env["public"], sealedbox.aad_for(owner, cid, "openai")),
        default_models=models or {"light": "gpt-mini", "strong": "gpt-big", "vision": "gpt-eye"},
        models_json={"probes": probes or {}}, auto_route=auto_route))
    env["db"].flush()
    return str(cid)


def _ctx(owner, input_=None, quota=None):
    ctx = ExecutionContext(run_id=str(uuid.uuid4()), workflow_id="w", workflow_version_id="v",
                           input=input_ or {"q": "hi"}, run_config={}, max_steps=25, max_runtime_seconds=120,
                           max_cost_usd=0.5, emitter=TraceEmitter("r", "w", "v"), owner_id=str(owner), quota=quota)
    ctx.budget.quota = quota
    return ctx


def _events(ctx, kind):
    return [e for e in ctx.emitter.events if e.event_type == kind]


def _exhaust_hosted(env, monkeypatch, owner):
    monkeypatch.setattr(env["settings"], "quota_enabled", True)
    monkeypatch.setattr(env["settings"], "quota_user_inference_requests", 0)
    return RunQuota.for_owner(owner, "user", uuid.uuid4())


def test_free_only_never_spends_a_users_key(env, monkeypatch, fake):
    owner = make_owner(env["db"])
    _cred(env, owner, auto_route=True)
    ctx = _ctx(owner, quota=_exhaust_hosted(env, monkeypatch, owner))
    with pytest.raises(QuotaExceededError):
        AgentNode().execute({"id": "a", "type": "agent", "config": {"modelPolicy": "cheap"}}, ctx, ctx.input)
    assert fake.requests == []


def test_auto_moves_to_an_authorised_key_when_hosted_quota_runs_out(env, monkeypatch, fake):
    owner = make_owner(env["db"])
    _cred(env, owner, auto_route=False)  # not authorised for automatic use
    cid = _cred(env, owner, auto_route=True)
    ctx = _ctx(owner, quota=_exhaust_hosted(env, monkeypatch, owner))
    out = AgentNode().execute({"id": "a", "type": "agent", "config": {"modelPolicy": "cheap",
                                                                       "resourceMode": "auto"}}, ctx, ctx.input)
    assert out["model"] == "gpt-mini" and len(fake.requests) == 1
    switched = _events(ctx, "resource_switched")[0].metadata_json
    assert switched["provider_connection_id"] == cid and switched["selected_resource"] == "byok"
    assert "quota" in switched["reason"].lower() and KEY not in str(switched)
    filt = [e.metadata_json for e in _events(ctx, "capability_filtered")][-1]
    assert any("automatic use not enabled" in v for v in filt["excluded_models"].values())
    # The key's spend is tracked against its own scope, not the hosted quota.
    assert ledger.usage(env["db"], f"credential:{cid}")["byok_spend_microusd"]["used"] > 0


def test_auto_without_an_authorised_key_keeps_the_quota_error(env, monkeypatch, fake):
    owner = make_owner(env["db"])
    _cred(env, owner, auto_route=False)
    ctx = _ctx(owner, quota=_exhaust_hosted(env, monkeypatch, owner))
    with pytest.raises(QuotaExceededError):
        AgentNode().execute({"id": "a", "type": "agent", "config": {"resourceMode": "auto"}}, ctx, ctx.input)
    assert fake.requests == []


def test_byok_only_requires_an_authorised_credential(env, fake):
    owner = make_owner(env["db"])
    ctx = _ctx(owner)
    with pytest.raises(CapabilityError, match="resource mode byok_only"):
        AgentNode().execute({"id": "a", "type": "agent", "config": {"resourceMode": "byok_only"}}, ctx, ctx.input)
    _cred(env, owner, auto_route=True)
    out = AgentNode().execute({"id": "a", "type": "agent", "config": {"resourceMode": "byok_only",
                                                                       "modelPolicy": "strong"}}, ctx, ctx.input)
    assert out["model"] == "gpt-big"


def test_byok_vision_needs_a_passed_image_probe(env, fake):
    owner = make_owner(env["db"])
    png = store_artifact(env["db"], env["root"], owner, samples.solid_shape("circle", (0, 0, 255)), kind="image",
                         media_type="image/png", metadata={"width": 400, "height": 400})
    unprobed = _cred(env, owner)
    ctx = _ctx(owner, {"artifacts": {"p": png}})
    with pytest.raises(CapabilityError, match="image_understanding=unprobed"):
        VisionNode().execute({"id": "v", "type": "vision", "config": {"credentialId": unprobed}}, ctx, ctx.input)
    probed = _cred(env, owner, probes={"gpt-eye": {"results": {"image_understanding": {"passed": True}}}})
    out = VisionNode().execute({"id": "v", "type": "vision", "config": {"credentialId": probed}}, ctx, ctx.input)
    assert out["model"] == "gpt-eye" and out["resource"] == "byok" and out["capability"] == "verified"
    sent = fake.requests[-1]["body"]["messages"][0]["content"]
    assert sent[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_unavailable_model_moves_only_to_a_compatible_one(env, monkeypatch, fake):
    owner = make_owner(env["db"])
    monkeypatch.setattr(env["settings"], "model_provider", "ollama")

    def entry(model, **states):
        e = caps.ModelEntry(model=model, provider="ollama", capabilities=dict(states), available=True)
        e.input_modalities, e.output_modalities = caps._modalities(e.capabilities)
        return e
    caps.set_registry_for_tests([entry("qwen2.5:3b", text_generation="verified"),
                                 entry("vl-a", image_understanding="verified", text_generation="verified"),
                                 entry("vl-b", image_understanding="verified", text_generation="verified")])

    class Flaky:
        kind = "ollama"
        calls: list[str] = []

        def generate(self, *, model, **kw):
            Flaky.calls.append(model)
            if model == "vl-a":
                raise ModelNotAvailableError("vl-a was removed from this worker")
            return ModelResponse(text="a blue circle", model_name=model, input_tokens=5, output_tokens=3)
    monkeypatch.setattr(media_common, "get_provider", lambda s=None: Flaky())
    png = store_artifact(env["db"], env["root"], owner, samples.solid_shape("circle", (0, 0, 255)), kind="image",
                         media_type="image/png", metadata={"width": 400, "height": 400})
    ctx = _ctx(owner, {"artifacts": {"p": png}})
    out = VisionNode().execute({"id": "v", "type": "vision", "config": {}}, ctx, ctx.input)
    assert out["model"] == "vl-b" and Flaky.calls == ["vl-a", "vl-b"]  # never the text model
    assert _events(ctx, "resource_switched")[0].metadata_json["from_model"] == "vl-a"


def test_a_failing_key_is_never_replaced_by_platform_models(env, monkeypatch, fake):
    owner = make_owner(env["db"])
    cid = _cred(env, owner, auto_route=True)
    monkeypatch.setattr("worker.engine.nodes.agent_node.get_provider",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("platform provider used")))
    monkeypatch.setattr("worker.engine.nodes.agent_node._resolve_fallback",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("platform fallback used")))
    ctx = _ctx(owner)
    fake.script.extend([(401, {"error": "bad key"}), (401, {"error": "bad key"})])
    with pytest.raises(byok.CredentialRejectedError):
        AgentNode().execute({"id": "a", "type": "agent", "config": {"credentialId": cid, "fallbackModel": "strong"}},
                            ctx, ctx.input)
    # The configured fallback stayed on the same key: both calls went to the user's provider.
    assert [r["body"]["model"] for r in fake.requests] == ["gpt-mini", "gpt-big"]


def test_embeddings_stay_on_hosted_models(env):
    owner = make_owner(env["db"])
    _cred(env, owner, auto_route=True)
    ctx = _ctx(owner, {"artifacts": {}})
    with pytest.raises(CapabilityError, match="embeddings through personal providers are not supported"):
        RetrieveNode().execute({"id": "k", "type": "retrieve", "config": {"query": "x", "scope": "library",
                                                                           "resourceMode": "byok_only"}},
                               ctx, ctx.input)


def test_a_failing_key_in_a_media_step_never_falls_back_to_a_hosted_model(env, monkeypatch, fake):
    """Audit B-5: auto mode; the hosted vision model is unavailable, so the step
    moves to the user's key; that key then fails. The configured fallback is a
    hosted model: it must not be used (it is planned per failing candidate)."""
    owner = make_owner(env["db"])
    monkeypatch.setattr(env["settings"], "model_provider", "ollama")
    e = caps.ModelEntry(model="vl-a", provider="ollama", available=True,
                        capabilities={"image_understanding": "verified", "text_generation": "verified"})
    e.input_modalities, e.output_modalities = caps._modalities(e.capabilities)
    caps.set_registry_for_tests([e])

    class Gone:
        kind = "ollama"

        def generate(self, *, model, **kw):
            raise ModelNotAvailableError("vl-a was removed from this worker")
    monkeypatch.setattr(media_common, "get_provider", lambda s=None: Gone())
    _cred(env, owner, auto_route=True, probes={"gpt-eye": {"results": {"image_understanding": {"passed": True}}}})
    png = store_artifact(env["db"], env["root"], owner, samples.solid_shape("circle", (0, 0, 255)), kind="image",
                         media_type="image/png", metadata={"width": 400, "height": 400})
    ctx = _ctx(owner, {"artifacts": {"p": png}})
    fake.script.extend([(500, {"error": "upstream exploded"})] * 3)
    with pytest.raises(Exception) as info:
        VisionNode().execute({"id": "v", "type": "vision", "config": {
            "resourceMode": "auto", "fallbackModel": "vl-a", "maxRetries": 0}}, ctx, ctx.input)
    assert not isinstance(info.value, AssertionError)
    assert not _events(ctx, "fallback_used")
    assert all(r["body"]["model"] == "gpt-eye" for r in fake.requests)

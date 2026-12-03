"""Phase 41: the vision node - capability filtering, authorised images, metering."""

from __future__ import annotations

import os

import pytest

from worker.ai import capabilities as caps
from worker.ai import capability_router
from worker.ai.content import UnsupportedContentError
from worker.ai.providers.base import ModelResponse
from worker.artifacts import ArtifactAccessError
from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.metering import _scrub_content
from worker.engine.nodes import media_common
from worker.engine.nodes.vision_node import VisionNode
from worker.engine.trace_emitter import TraceEmitter
from worker.media import samples
from tests.multimodal_support import make_owner, store_artifact, use_session


@pytest.fixture
def store_root(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "artifact_store_dir", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _reset_registry():
    yield
    caps.set_registry_for_tests(None)


def _entry(model: str, provider: str = "ollama", roles: tuple[str, ...] = (), **states: str) -> caps.ModelEntry:
    e = caps.ModelEntry(model=model, provider=provider, capabilities=dict(states), available=True, roles=list(roles))
    e.input_modalities, e.output_modalities = caps._modalities(e.capabilities)
    return e


TEXT = _entry("qwen2.5:3b", text_generation="verified", structured_output="verified")
VISION = _entry("qwen2.5vl:3b", roles=("vision",), text_generation="verified", image_understanding="verified",
                structured_output="verified")
DECLARED = _entry("newvision:1b", text_generation="declared", image_understanding="declared")


def _ctx(owner, input_=None) -> ExecutionContext:
    return ExecutionContext(run_id="r", workflow_id="w", workflow_version_id="v", input=input_ or {},
                            run_config={}, max_steps=25, max_runtime_seconds=120, max_cost_usd=0.5,
                            emitter=TraceEmitter("r", "w", "v"), owner_id=str(owner))


def _events(ctx, kind):
    return [e for e in ctx.emitter.events if e.event_type == kind]


def _png(db, root, owner):
    return store_artifact(db, root, owner, samples.solid_shape("circle", (30, 80, 220)), kind="image",
                          media_type="image/png", metadata={"width": 400, "height": 400})


class FakeOllama:
    """Records exactly what would be sent to Ollama, after the image loader ran."""

    kind = "ollama"
    supports_images = True

    def __init__(self, fail_models=()):
        self.calls = []
        self.fail_models = set(fail_models)

    def generate(self, *, model, messages, temperature=0.2, max_tokens=512, image_loader=None, **extra):
        from worker.ai.content import to_ollama

        wire = to_ollama(messages, image_loader)
        self.calls.append({"model": model, "wire": wire, **extra})
        if model in self.fail_models:
            raise RuntimeError("model crashed")
        return ModelResponse(text='{"colour": "blue", "shape": "circle"}', model_name=model, input_tokens=420,
                             output_tokens=12, estimated_cost_usd=0.0, latency_ms=900)


def test_mock_vision_reports_simulated_and_traces_artifacts(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    aid = _png(db_session, store_root, owner)
    ctx = _ctx(owner, {"artifacts": {"photo": aid}})
    out = VisionNode().execute({"id": "v1", "type": "vision", "config": {"prompt": "What is shown?"}}, ctx, ctx.input)
    assert out["type"] == "vision_output" and "pixels not read" in out["text"]
    assert out["capability"] == "simulated" and out["images"][0]["artifact_id"] == aid
    loaded = _events(ctx, "artifact_loaded")[0].metadata_json
    assert loaded["artifact_id"] == aid and "path" not in loaded
    filt = _events(ctx, "capability_filtered")[0].metadata_json
    assert filt["required_capabilities"] == ["image_understanding"]
    called = _events(ctx, "model_called")[0].metadata_json
    assert called["images"] == 1 and called["image_tokens_estimate"] > 0


def test_no_vision_model_is_an_explicit_error_not_a_text_fallback(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    monkeypatch.setattr(get_settings(), "model_provider", "ollama")
    caps.set_registry_for_tests([TEXT, DECLARED])
    owner = make_owner(db_session)
    ctx = _ctx(owner, {"artifacts": {"photo": _png(db_session, store_root, owner)}})
    with pytest.raises(capability_router.CapabilityError) as err:
        VisionNode().execute({"id": "v1", "type": "vision", "config": {}}, ctx, ctx.input)
    msg = str(err.value)
    assert "qwen2.5:3b (lacks image_understanding=absent)" in msg
    assert "newvision:1b (lacks image_understanding=declared)" in msg  # declared is not enough
    assert not _events(ctx, "model_called")


def test_pinned_and_fallback_models_must_see_images(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    monkeypatch.setattr(get_settings(), "model_provider", "ollama")
    caps.set_registry_for_tests([TEXT, VISION])
    owner = make_owner(db_session)
    ctx = _ctx(owner, {"artifacts": {"photo": _png(db_session, store_root, owner)}})
    with pytest.raises(capability_router.CapabilityError, match="Pinned model qwen2.5:3b"):
        VisionNode().execute({"id": "v1", "type": "vision", "config": {"model": "qwen2.5:3b"}}, ctx, ctx.input)
    with pytest.raises(capability_router.CapabilityError, match="Pinned model qwen2.5:3b"):
        VisionNode().execute({"id": "v1", "type": "vision", "config": {"fallbackModel": "qwen2.5:3b"}},
                             ctx, ctx.input)


def test_ollama_call_carries_pixels_keep_alive_format_and_image_budget(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    monkeypatch.setattr(get_settings(), "model_provider", "ollama")
    caps.set_registry_for_tests([TEXT, VISION])
    fake = FakeOllama()
    monkeypatch.setattr(media_common, "get_provider", lambda s=None: fake)
    owner = make_owner(db_session)
    ctx = _ctx(owner, {"artifacts": {"photo": _png(db_session, store_root, owner)}})
    schema = {"type": "object", "properties": {"colour": {"type": "string"}}}
    out = VisionNode().execute({"id": "v1", "type": "vision", "config": {
        "prompt": "Colour and shape?", "responseFormat": schema}}, ctx, ctx.input)
    call = fake.calls[0]
    assert call["model"] == "qwen2.5vl:3b" and call["keep_alive"] == get_settings().vision_keep_alive
    assert call["format"] == schema and len(call["wire"][0]["images"]) == 1
    assert out["json"] == {"colour": "blue", "shape": "circle"} and out["capability"] == "verified"
    # The reservation covered the image patches, not just the prompt text.
    assert _events(ctx, "model_completed")[0].metadata_json["reserved_tokens"] > 196
    filt = _events(ctx, "capability_filtered")[0].metadata_json
    assert filt["selected_model"] == "qwen2.5vl:3b" and "qwen2.5:3b" in filt["excluded_models"]


def test_fallback_only_to_another_vision_model(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    monkeypatch.setattr(get_settings(), "model_provider", "ollama")
    other = _entry("llava:7b", text_generation="verified", image_understanding="verified")
    caps.set_registry_for_tests([TEXT, VISION, other])
    fake = FakeOllama(fail_models={"qwen2.5vl:3b"})
    monkeypatch.setattr(media_common, "get_provider", lambda s=None: fake)
    owner = make_owner(db_session)
    ctx = _ctx(owner, {"artifacts": {"photo": _png(db_session, store_root, owner)}})
    out = VisionNode().execute({"id": "v1", "type": "vision", "config": {
        "fallbackModel": "llava:7b", "maxRetries": 0}}, ctx, ctx.input)
    assert out["model"] == "llava:7b" and [c["model"] for c in fake.calls] == ["qwen2.5vl:3b", "llava:7b"]
    assert _events(ctx, "fallback_used")


def test_non_image_inputs_are_refused_with_a_pointer(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    wav = store_artifact(db_session, store_root, owner, b"RIFF....WAVE", kind="audio", media_type="audio/wav")
    ctx = _ctx(owner, {"artifacts": {"photo": _png(db_session, store_root, owner), "call": wav}})
    with pytest.raises(UnsupportedContentError, match="use a transcribe node first"):
        VisionNode().execute({"id": "v1", "type": "vision", "config": {}}, ctx, ctx.input)
    # Selecting only the image works: nothing is dropped silently, the user chose.
    out = VisionNode().execute({"id": "v1", "type": "vision", "config": {"artifacts": "photo"}}, ctx, ctx.input)
    assert len(out["images"]) == 1


def test_other_tenants_artifacts_are_unreadable(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    owner, intruder = make_owner(db_session), make_owner(db_session)
    aid = _png(db_session, store_root, owner)
    ctx = _ctx(intruder, {"artifacts": {"photo": aid}})
    with pytest.raises(ArtifactAccessError):
        VisionNode().execute({"id": "v1", "type": "vision", "config": {}}, ctx, ctx.input)


def test_pdf_pages_render_in_a_child_process(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    pdf = samples.text_pdf([["Page one"], ["Page two"], ["Page three"]])
    aid = store_artifact(db_session, store_root, owner, pdf, kind="document", media_type="application/pdf",
                         metadata={"page_count": 3})
    ctx = _ctx(owner, {"artifacts": {"doc": aid}})
    refs = media_common.load_artifacts("v1", "doc", ctx)
    imgs = media_common.image_inputs(refs, pages=[2], max_pages=4, max_side=640)
    assert imgs.parts == [{"type": "image", "artifact_id": aid, "page": 2}]
    from worker.ai.content import ImagePart

    png = imgs.loader(ctx, 640)(ImagePart(artifact_id=aid, page=2))
    assert png.startswith(b"\x89PNG")
    with pytest.raises(UnsupportedContentError, match="outside 1-3"):
        media_common.image_inputs(refs, pages=[7], max_pages=4, max_side=640)
    with pytest.raises(UnsupportedContentError, match="at most 2 page images"):
        media_common.image_inputs(refs, pages=None, max_pages=2, max_side=640)


def test_secret_scrubbing_keeps_typed_parts():
    parts = [{"type": "text", "text": "key sk-abcdefghijklmnopqrstuvwxyz123456"},
             {"type": "image", "artifact_id": "a"}]
    out = _scrub_content(parts)
    assert out[1] == {"type": "image", "artifact_id": "a"} and "abcdefghijklmnop" not in out[0]["text"]


@pytest.mark.skipif(not os.environ.get("STAGEHAND_LIVE_VISION"), reason="set STAGEHAND_LIVE_VISION=1 (local Ollama)")
def test_live_qwen25vl_reads_an_alert_code(db_session, store_root, monkeypatch):
    """Real inference: qwen2.5vl:3b reads a number out of a synthetic screenshot."""
    use_session(monkeypatch, db_session)
    s = get_settings()
    monkeypatch.setattr(s, "model_provider", "ollama")
    caps.set_registry_for_tests(None)
    owner = make_owner(db_session)
    shot = samples.text_image(["Payment service degraded", "ERROR CODE 4417", "Region: us-east-2"],
                              header=("INCIDENT", (200, 40, 40)))
    aid = store_artifact(db_session, store_root, owner, shot, kind="image", media_type="image/png",
                         metadata={"width": 800, "height": 400})
    ctx = _ctx(owner, {"artifacts": {"shot": aid}})
    out = VisionNode().execute({"id": "v1", "type": "vision", "config": {
        "prompt": "Extract the error code and region from this screenshot as JSON.",
        "responseFormat": {"type": "object", "properties": {"error_code": {"type": "string"},
                                                            "region": {"type": "string"}},
                           "required": ["error_code", "region"]}}}, ctx, ctx.input)
    print("LIVE", out["model"], out["json"], [(e.event_type, e.latency_ms, e.input_tokens) for e in ctx.emitter.events])
    assert out["model"].startswith("qwen2.5vl") and out["capability"] == "verified"
    assert "4417" in str(out["json"]["error_code"]) and "us-east-2" in out["json"]["region"].lower()

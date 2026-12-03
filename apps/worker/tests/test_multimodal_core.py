"""Phase 39: content parts, capability registry, authorised artifact access."""

from __future__ import annotations

import base64
import io
import uuid

import pytest

from worker import artifacts
from worker.ai import capabilities as caps
from worker.ai.content import (
    UnsupportedContentError,
    image_token_estimate,
    modalities,
    parse_parts,
    text_of,
    to_ollama,
)
from worker.ai.providers.base import estimate_tokens
from worker.ai.providers.mock_provider import MockModelProvider
from worker.config import get_settings
from worker.media import metrics, samples
from tests.multimodal_support import make_owner, store_artifact, use_session


@pytest.fixture
def store_root(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "artifact_store_dir", str(tmp_path))
    return tmp_path


def test_text_messages_are_unchanged():
    msgs = [{"role": "user", "content": "hello"}]
    assert modalities(msgs) == {"text"}
    assert to_ollama(msgs, lambda p: b"") == msgs
    assert estimate_tokens(msgs) == 1


def test_parts_become_ollama_images_without_bytes_in_the_message():
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "what is shown?"},
        {"type": "image", "artifact_id": "a1"},
        {"type": "structured", "data": {"k": 1}},
    ]}]
    assert modalities(msgs) == {"text", "image", "structured"}
    assert "image" not in text_of(msgs[0]["content"])  # bytes never in text
    out = to_ollama(msgs, lambda p: b"PNGDATA" if p.artifact_id == "a1" else b"")
    assert out[0]["images"] == [base64.b64encode(b"PNGDATA").decode()]
    assert out[0]["content"] == 'what is shown?\n\n{"k": 1}'
    # the original message (what gets traced/checkpointed) still holds the id only
    assert msgs[0]["content"][1] == {"type": "image", "artifact_id": "a1"}


def test_document_and_audio_parts_are_refused_not_dropped():
    for part in ({"type": "document", "artifact_id": "d"}, {"type": "audio", "artifact_id": "x"}):
        with pytest.raises(UnsupportedContentError):
            to_ollama([{"role": "user", "content": [part]}], lambda p: b"")
    with pytest.raises(UnsupportedContentError):
        parse_parts([{"type": "video", "artifact_id": "v"}])


def test_mock_provider_says_it_did_not_read_pixels():
    r = MockModelProvider().generate(model="m", messages=[{"role": "user", "content": [
        {"type": "text", "text": "describe"}, {"type": "image", "artifact_id": "a"}]}])
    assert "pixels not read" in r.text


def test_image_token_estimate_scales_with_resize():
    assert image_token_estimate(1280, 720, 1280) == (1280 // 28 + 1) * (720 // 28 + 1)
    assert image_token_estimate(4000, 4000, 1280) == image_token_estimate(1280, 1280, 1280)


def _entry(**capabilities):
    e = caps.ModelEntry(model="m", provider="ollama", capabilities=dict(capabilities), available=True)
    e.input_modalities, e.output_modalities = caps._modalities(e.capabilities)
    return e


def test_capability_states():
    e = _entry(text_generation="declared", image_understanding="declared")
    assert e.has("text_generation", allow_declared=True)
    assert not e.has("image_understanding")  # declared only: not eligible for images
    probes = {"models": {"m": {"probed_at": "t", "results": {
        "image_understanding": {"passed": True}, "tool_calling": {"passed": False},
        "document_processing": {"passed": True}}}}}
    e.capabilities["tool_calling"] = "declared"
    caps._apply_probes(e, probes)
    assert e.state("image_understanding") == "verified"
    assert e.state("tool_calling") == "failed"
    # a model gains document processing only by passing its probe
    assert e.state("document_processing") == "verified"
    assert caps._modalities(e.capabilities) == (["document", "image", "text"], ["text"])


def test_registry_never_claims_untested_capabilities(monkeypatch):
    # An Ollama card that declares vision for an unprobed model: declared, not verified.
    monkeypatch.setattr(caps, "load_probes", lambda: {"models": {}})

    class FakeOllama:
        def list_models(self):
            return [{"name": "newvision:1b", "size": 1, "details": {"quantization_level": "Q4"}}]

        def show(self, name):
            return {"capabilities": ["completion", "vision"], "model_info": {"x.context_length": 4096}}

    import worker.ai.providers.ollama_provider as op

    monkeypatch.setattr(op, "OllamaProvider", lambda *a, **k: FakeOllama())
    s = get_settings()
    monkeypatch.setattr(s, "model_provider", "ollama")
    reg = {e.model: e for e in caps.build_registry(s)}
    v = reg["newvision:1b"]
    assert v.state("image_understanding") == "declared" and not v.has("image_understanding")
    assert v.context_length == 4096 and v.resources["quantization"] == "Q4"
    assert {"tesseract", "pdfium"} <= set(reg) and any(k.startswith("whisper.cpp:") for k in reg)


def test_recorded_probes_exist_for_the_shipped_models():
    rec = caps.load_probes()
    assert rec["models"]["qwen2.5vl:3b"]["results"]["image_understanding"]["passed"] is True
    assert "tool_calling" not in rec["models"]["qwen2.5vl:3b"]["results"]  # not declared by Ollama
    assert rec["host"]["ollama_version"]


def test_artifact_load_checks_owner_and_storage(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    owner, other = make_owner(db_session), make_owner(db_session)
    aid = store_artifact(db_session, store_root, owner, samples.solid_shape("square", (0, 0, 0)),
                         kind="image", media_type="image/png", metadata={"width": 400, "height": 400})
    ref = artifacts.load(aid, str(owner))
    assert ref.kind == "image" and ref.read_bytes().startswith(b"\x89PNG")
    assert "path" not in ref.summary() and ref.summary()["metadata"]["width"] == 400
    for bad_owner in (str(other), None):
        with pytest.raises(artifacts.ArtifactAccessError):
            artifacts.load(aid, bad_owner)
    with pytest.raises(artifacts.ArtifactAccessError):
        artifacts.load(str(uuid.uuid4()), str(owner))
    with pytest.raises(artifacts.ArtifactAccessError):
        artifacts.load("../../etc/passwd", str(owner))
    ref.path.unlink()
    with pytest.raises(artifacts.ArtifactAccessError, match="no longer stored"):
        artifacts.load(aid, str(owner))


def test_preprocessing_cache_is_content_addressed(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    a = store_artifact(db_session, store_root, owner, b"same bytes", kind="text", media_type="text/plain")
    b = store_artifact(db_session, store_root, owner, b"same bytes", kind="text", media_type="text/plain")
    calls = []

    def compute():
        calls.append(1)
        return {"text": "x"}
    first = artifacts.cached(artifacts.load(a, str(owner)), "proc", "1", {"p": 1}, compute)
    second = artifacts.cached(artifacts.load(b, str(owner)), "proc", "1", {"p": 1}, compute)
    assert (first.hit, second.hit, len(calls)) == (False, True, 1)
    # A new processor version or different parameters recompute.
    artifacts.cached(artifacts.load(a, str(owner)), "proc", "2", {"p": 1}, compute)
    artifacts.cached(artifacts.load(a, str(owner)), "proc", "1", {"p": 2}, compute)
    assert len(calls) == 3


def test_resolve_refs_accepts_names_ids_and_lists():
    class Ctx:
        input = {"artifacts": {"invoice": "11111111-1111-1111-1111-111111111111"}}
    assert artifacts.resolve_refs("invoice", Ctx()) == ["11111111-1111-1111-1111-111111111111"]
    assert artifacts.resolve_refs(["a", {"artifact_id": "b"}], Ctx()) == ["a", "b"]
    assert artifacts.resolve_refs(None, Ctx()) == []


def test_metrics():
    assert metrics.wer("reset my password", "reset my password.") == 0
    assert metrics.wer("order four five seven two", "Order 4572") == 0
    assert metrics.cer("abc", "abd") == pytest.approx(1 / 3)
    acc = metrics.field_accuracy({"total": "1,250.00", "po": None}, {"total": 1250, "po": "PO-1"})
    assert acc["fields"] == {"total": True, "po": False} and acc["fabricated"] == ["po"]
    assert metrics.precision_recall(["a", "b"], {"a", "c"}) == {"precision": 0.5, "recall": 0.5}


def test_samples_are_valid_media():
    from PIL import Image

    Image.open(io.BytesIO(samples.text_image(["hi"]))).verify()
    Image.open(io.BytesIO(samples.bar_chart("t", {"a": 1, "b": 2}))).verify()
    assert samples.text_pdf([["x"]]).startswith(b"%PDF")
    assert samples.scanned_pdf([["x"]]).startswith(b"%PDF")

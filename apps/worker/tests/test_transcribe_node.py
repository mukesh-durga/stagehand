"""Phase 43: speech transcription with whisper.cpp (transcription, not understanding)."""

from __future__ import annotations

from pathlib import Path

import pytest

from worker.ai import capabilities as caps
from worker.ai.capability_router import CapabilityError
from worker.ai.content import UnsupportedContentError
from worker.artifacts import ArtifactAccessError
from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.nodes import transcribe_node
from worker.engine.nodes.transcribe_node import TranscribeNode
from worker.engine.trace_emitter import TraceEmitter
from worker.media import audio, metrics, samples
from tests.multimodal_support import make_owner, store_artifact, use_session

CALL = Path(__file__).parent / "data" / "support_call.wav"
REFERENCE = ("Hi, this is Dana from accounting. Our invoice export has failed twice since Monday with error "
             "code 5021. Please escalate it before the quarter closes on Friday.")


def _whisper_ready() -> bool:
    try:
        return transcribe_node._engine() is not None
    except CapabilityError:
        return False


needs_whisper = pytest.mark.skipif(not _whisper_ready(), reason="whisper.cpp or its model is not installed")


@pytest.fixture
def store_root(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "artifact_store_dir", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _reset_registry():
    yield
    caps.set_registry_for_tests(None)


def _ctx(owner, artifacts_):
    return ExecutionContext(run_id="r", workflow_id="w", workflow_version_id="v", input={"artifacts": artifacts_},
                            run_config={}, max_steps=25, max_runtime_seconds=120, max_cost_usd=0.5,
                            emitter=TraceEmitter("r", "w", "v"), owner_id=str(owner))


def _wav(db, root, owner, data=None):
    return store_artifact(db, root, owner, data or CALL.read_bytes(), kind="audio", media_type="audio/wav",
                          metadata={"duration_s": 10.9, "sample_rate": 16000, "channels": 1})


def _run(ctx, **cfg):
    return TranscribeNode().execute({"id": "t1", "type": "transcribe", "config": cfg}, ctx, ctx.input)


@needs_whisper
def test_real_transcript_with_timestamps_language_and_cache(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    ctx = _ctx(owner, {"call": _wav(db_session, store_root, owner)})
    out = _run(ctx)
    assert metrics.wer(REFERENCE, out["text"]) <= 0.25, out["text"]
    assert out["language"] == "en" and out["engine"].startswith("whisper.cpp:")
    starts = [s["start_ms"] for s in out["segments"]]
    assert starts == sorted(starts) and all(s["end_ms"] >= s["start_ms"] for s in out["segments"])
    assert "not analysed" in out["scope"]
    _run(ctx)
    hits = [e.metadata_json["cache_hit"] for e in ctx.emitter.events if e.event_type == "transcription_completed"]
    assert hits == [False, True]


def test_transcript_shape_with_a_stubbed_engine(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    entry = caps.ModelEntry(model="whisper.cpp:base", provider="whisper.cpp", kind="processor",
                            capabilities={"audio_transcription": "verified"}, available=True)
    caps.set_registry_for_tests([entry])
    seen = {}

    def fake(path, *, language, cancel):
        seen["language"] = language
        return {"text": "hello there", "language": "en", "segments": [
            {"start_ms": 0, "end_ms": 900, "text": "hello"}, {"start_ms": 900, "end_ms": 1500, "text": "there"}],
            "speech_end_ms": 1500, "model": "whisper.cpp:base", "duration_ms": 5}
    monkeypatch.setattr(audio, "transcribe", fake)
    owner = make_owner(db_session)
    a, b = _wav(db_session, store_root, owner, b"RIFF-one"), _wav(db_session, store_root, owner, b"RIFF-two")
    out = _run(_ctx(owner, {"first": a, "second": b}), language="EN")
    assert seen["language"] == "en" and len(out["segments"]) == 4
    assert {s["artifact_id"] for s in out["segments"]} == {a, b}
    assert out["text"].startswith("[f.audio]") and out["language"] == "en"


def test_missing_engine_is_a_capability_error(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    caps.set_registry_for_tests([caps.ModelEntry(model="whisper.cpp:base", provider="whisper.cpp", kind="processor",
                                                 capabilities={"audio_transcription": "verified"}, available=False)])
    owner = make_owner(db_session)
    with pytest.raises(CapabilityError, match="available=False"):
        _run(_ctx(owner, {"call": _wav(db_session, store_root, owner)}))


def test_non_audio_and_foreign_artifacts_are_refused(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    owner, other = make_owner(db_session), make_owner(db_session)
    png = store_artifact(db_session, store_root, owner, samples.solid_shape("square", (0, 0, 0)), kind="image",
                         media_type="image/png", metadata={"width": 400, "height": 400})
    with pytest.raises(UnsupportedContentError, match="use a vision node"):
        _run(_ctx(owner, {"shot": png}))
    with pytest.raises(ArtifactAccessError):
        _run(_ctx(other, {"call": _wav(db_session, store_root, owner)}))
    with pytest.raises(UnsupportedContentError, match="language must be"):
        _run(_ctx(owner, {}), language="en-GB; rm")

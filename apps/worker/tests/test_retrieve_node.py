"""Phase 44: owner-scoped retrieval with source attribution."""

from __future__ import annotations

import hashlib
import math
import os
import re

import pytest

from worker.ai import capabilities as caps
from worker.ai.capability_router import CapabilityError
from worker.ai.content import UnsupportedContentError
from worker.artifacts import ArtifactAccessError
from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.nodes.retrieve_node import RetrieveNode
from worker.engine.trace_emitter import TraceEmitter
from worker.media import audio, embed, retrieval, samples
from tests.multimodal_support import make_owner, store_artifact, use_session

PAGES = [["Travel policy", "Economy class is required for flights under six hours.",
          "Hotel stays are capped at 180 dollars per night."],
         ["Security policy", "Laptops must use full disk encryption.",
          "Passwords rotate every ninety days and multi factor authentication is mandatory."]]


@pytest.fixture
def store_root(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "artifact_store_dir", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _registry():
    yield
    caps.set_registry_for_tests(None)


def _bow(text: str, dims: int = 128) -> list[float]:
    v = [0.0] * dims
    for w in re.findall(r"[a-z]+", text.lower()):
        if len(w) > 3:
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % dims] += 1.0  # noqa: S324 - test hashing
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


@pytest.fixture
def fake_embed(monkeypatch):
    calls = []

    def fake(texts, *, model=None, prefix=""):
        calls.append(len(texts))
        return [_bow(t) for t in texts], 3
    monkeypatch.setattr(embed, "embed_texts", fake)
    e = caps.ModelEntry(model="nomic-embed-text:latest", provider="ollama", capabilities={"embedding": "verified"},
                        available=True, roles=["embedding"])
    caps.set_registry_for_tests([e])
    return calls


def _ctx(owner, artifacts_, upstream=None):
    return ExecutionContext(run_id="r", workflow_id="w", workflow_version_id="v", input={"artifacts": artifacts_},
                            run_config={}, max_steps=25, max_runtime_seconds=120, max_cost_usd=0.5,
                            emitter=TraceEmitter("r", "w", "v"), owner_id=str(owner))


def _run(ctx, node_input=None, **cfg):
    return RetrieveNode().execute({"id": "k1", "type": "retrieve", "config": cfg}, ctx, node_input or ctx.input)


def _policy(db, root, owner):
    return store_artifact(db, root, owner, samples.text_pdf(PAGES), kind="document", media_type="application/pdf",
                          metadata={"page_count": 2})


def test_results_cite_page_and_reuse_the_index(db_session, store_root, monkeypatch, fake_embed):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    ctx = _ctx(owner, {"policy": _policy(db_session, store_root, owner)})
    out = _run(ctx, {"question": "Is multi factor authentication mandatory for passwords?"},
               query="{{question}}", topK=1, minScore=0.0)
    top = out["results"][0]
    assert top["page"] == 2 and "multi factor" in top["text"] and top["citation"] == "f.document, page 2"
    assert out["context"].startswith("[1] (f.document, page 2)") and "pixels" in out["note"]
    assert fake_embed == [2, 1]  # two page chunks, one query
    _run(ctx, {"question": "hotel cap"}, query="{{question}}", minScore=0.0)
    assert fake_embed == [2, 1, 1]  # second run: index reused, only the query embedded
    indexed = [e.metadata_json["cache_hit"] for e in ctx.emitter.events if e.event_type == "artifact_indexed"]
    assert indexed == [False, True]


def test_transcript_chunks_carry_time_ranges(db_session, store_root, monkeypatch, fake_embed):
    use_session(monkeypatch, db_session)
    caps.set_registry_for_tests([
        caps.ModelEntry(model="nomic-embed-text:latest", provider="ollama", capabilities={"embedding": "verified"},
                        available=True, roles=["embedding"]),
        caps.ModelEntry(model="whisper.cpp:base", provider="whisper.cpp", kind="processor", available=True,
                        capabilities={"audio_transcription": "verified"})])
    monkeypatch.setattr(audio, "transcribe", lambda path, *, language, cancel: {
        "text": "", "language": "en", "speech_end_ms": 9000, "model": "whisper.cpp:base", "duration_ms": 1,
        "segments": [{"start_ms": 0, "end_ms": 4000, "text": "My laptop encryption keeps failing."},
                     {"start_ms": 4000, "end_ms": 9000, "text": "The hotel booking was fine though."}]})
    owner = make_owner(db_session)
    wav = store_artifact(db_session, store_root, owner, b"RIFF-call", kind="audio", media_type="audio/wav")
    out = _run(_ctx(owner, {"call": wav}), {"q": "laptop encryption"}, query="{{q}}", minScore=0.0)
    hit = out["results"][0]
    assert hit["source"] == "transcript" and hit["locator"] == {"start_ms": 0, "end_ms": 9000}
    assert hit["citation"].endswith("0.0-9.0 s")


def test_tenants_never_see_each_others_chunks(db_session, store_root, monkeypatch, fake_embed):
    use_session(monkeypatch, db_session)
    alice, bob = make_owner(db_session), make_owner(db_session)
    pid = _policy(db_session, store_root, alice)
    _run(_ctx(alice, {"policy": pid}), {"q": "encryption"}, query="{{q}}", minScore=0.0)
    bob_lib = _run(_ctx(bob, {}), {"q": "encryption laptops"}, query="{{q}}", scope="library", minScore=0.0)
    assert bob_lib["results"] == [] and bob_lib["no_results"]
    with pytest.raises(ArtifactAccessError):
        _run(_ctx(bob, {"policy": pid}), {"q": "encryption"}, query="{{q}}")
    # Alice's library search finds her own chunks.
    assert _run(_ctx(alice, {}), {"q": "encryption laptops"}, query="{{q}}", scope="library",
                minScore=0.0)["results"]


def test_capability_and_query_errors(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    caps.set_registry_for_tests([caps.ModelEntry(model="qwen2.5:3b", provider="ollama", available=True,
                                                 capabilities={"text_generation": "verified"})])
    ctx = _ctx(owner, {"policy": _policy(db_session, store_root, owner)})
    with pytest.raises(CapabilityError, match="embedding"):
        _run(ctx, {"q": "x"}, query="{{q}}")
    with pytest.raises(UnsupportedContentError, match="rendered empty"):
        _run(ctx, {}, query="{{missing}}")


def test_segment_chunking_overlaps_by_one_segment():
    segs = [{"start_ms": i * 1000, "end_ms": (i + 1) * 1000, "text": "w" * 300} for i in range(5)]
    chunks = retrieval.chunks_from_segments(segs, max_chars=700)
    assert [c["locator"] for c in chunks] == [{"start_ms": 0, "end_ms": 2000}, {"start_ms": 1000, "end_ms": 3000},
                                              {"start_ms": 2000, "end_ms": 4000}, {"start_ms": 3000, "end_ms": 5000}]


@pytest.mark.skipif(not os.environ.get("STAGEHAND_LIVE_VISION"), reason="set STAGEHAND_LIVE_VISION=1 (local Ollama)")
def test_live_nomic_embed_finds_the_right_page(db_session, store_root, monkeypatch):
    use_session(monkeypatch, db_session)
    monkeypatch.setattr(get_settings(), "model_provider", "ollama")
    caps.set_registry_for_tests(None)
    owner = make_owner(db_session)
    ctx = _ctx(owner, {"policy": _policy(db_session, store_root, owner)})
    out = _run(ctx, {"q": "How often do I have to change my password?"}, query="{{q}}", topK=2)
    print("LIVE", [(r["page"], r["score"]) for r in out["results"]], out["embedding_model"])
    assert out["results"][0]["page"] == 2


def test_deleted_or_expired_artifacts_drop_out_of_library_search(db_session, store_root, monkeypatch, fake_embed):
    """Audit M-8 / Q-4: chunks are only served while their artifact is readable."""
    from datetime import datetime, timedelta, timezone

    import uuid

    from worker.models import Artifact

    use_session(monkeypatch, db_session)
    alice = make_owner(db_session)
    pid = _policy(db_session, store_root, alice)
    _run(_ctx(alice, {"policy": pid}), {"q": "encryption"}, query="{{q}}", minScore=0.0)  # indexes it

    def library() -> list:
        return _run(_ctx(alice, {}), {"q": "encryption laptops"}, query="{{q}}", scope="library",
                    minScore=0.0)["results"]

    assert library()
    art = db_session.get(Artifact, uuid.UUID(pid))
    art.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.flush()
    assert library() == []
    with pytest.raises(ArtifactAccessError, match="expired"):
        _run(_ctx(alice, {"policy": pid}), {"q": "encryption"}, query="{{q}}")
    art.expires_at = None
    art.status = "deleted"
    db_session.flush()
    assert library() == []


def test_embedding_calls_count_against_the_hosted_quota(db_session, store_root, monkeypatch, fake_embed):
    """Audit Q-11: indexing and each query call the hosted embedding model."""
    import uuid

    from worker import quota_ledger as ledger
    from worker.config import get_settings
    from worker.quotas import RunQuota

    use_session(monkeypatch, db_session)
    monkeypatch.setattr(get_settings(), "quota_enabled", True)
    owner = make_owner(db_session)
    pid = _policy(db_session, store_root, owner)
    ctx = _ctx(owner, {"policy": pid})
    ctx.quota = RunQuota.for_owner(owner, "user", uuid.uuid4())
    _run(ctx, {"q": "encryption"}, query="{{q}}", minScore=0.0)  # index + query
    _run(ctx, {"q": "laptops"}, query="{{q}}", minScore=0.0)     # index reused + query
    used = ledger.usage(db_session, f"user:{owner}")["inference_requests"]["used"]
    assert used == 3 and ledger.usage(db_session, f"user:{owner}")["inference_requests"]["reserved"] == 0

"""Phase 46: cross-modal DAGs through the real orchestrator.

document and transcribe branches run in parallel, an agent joins them, and
the derived-content cache is shared by branches reading the same artifact.
"""

from __future__ import annotations

import threading
import time

import pytest

from worker.ai import capabilities as caps
from worker.config import get_settings
from worker.engine.orchestrator import execute_run
from worker.media import audio, ocr, samples
from worker.models import Workflow
from tests.multimodal_support import make_owner, store_artifact, use_session


def _node(nid, ntype, **config):
    return {"id": nid, "type": ntype, "position": {"x": 0, "y": 0}, "config": config}


def _edge(a, b):
    return {"id": f"{a}-{b}", "source": a, "target": b}


@pytest.fixture
def env(db_session, monkeypatch, tmp_path):
    use_session(monkeypatch, db_session, share_with_run_store=True)
    s = get_settings()
    monkeypatch.setattr(s, "artifact_store_dir", str(tmp_path))
    whisper = caps.ModelEntry(model="whisper.cpp:base", provider="whisper.cpp", kind="processor", available=True,
                              capabilities={"audio_transcription": "verified"})
    caps.set_registry_for_tests([*caps._mock_entries(s), whisper])
    yield {"db": db_session, "root": tmp_path}
    caps.set_registry_for_tests(None)


def _owned_run(db, make_run, graph, owner, input_json):
    run = make_run(graph, input_json=input_json)
    db.get(Workflow, run.workflow_id).owner_id = owner
    db.flush()
    return run


def test_document_and_audio_branches_join_in_an_agent(env, make_run, monkeypatch):
    db = env["db"]
    owner = make_owner(db)
    pdf = store_artifact(db, env["root"], owner, samples.text_pdf([["Invoice INV-2048", "Total due: $315.50"]]),
                         kind="document", media_type="application/pdf", metadata={"page_count": 1})
    wav = store_artifact(db, env["root"], owner, b"RIFF-call", kind="audio", media_type="audio/wav",
                         metadata={"duration_s": 4})
    active: list[str] = []
    overlap = {"seen": False}

    def slow_transcribe(path, *, language, cancel):
        active.append("hear")
        time.sleep(0.3)  # long enough for the document branch to run alongside
        overlap["seen"] = overlap["seen"] or "doc" in active
        return {"text": "Please pay invoice INV-2048 today.", "language": "en", "segments": [
            {"start_ms": 0, "end_ms": 2500, "text": "Please pay invoice INV-2048 today."}],
            "speech_end_ms": 2500, "model": "whisper.cpp:base", "duration_ms": 300}
    monkeypatch.setattr(audio, "transcribe", slow_transcribe)
    from worker.engine.nodes import document_node

    real_pages = document_node.DocumentNode._pages

    def tracking_pages(self, *a, **k):
        active.append("doc")
        time.sleep(0.1)
        return real_pages(self, *a, **k)
    monkeypatch.setattr(document_node.DocumentNode, "_pages", tracking_pages)

    graph = {"nodes": [
        _node("in", "input"),
        _node("doc", "document", artifacts="invoice"),
        _node("hear", "transcribe", artifacts="call"),
        _node("join", "agent", modelPolicy="cheap", prompt="Reconcile the call with the invoice.",
              inputTemplate="Invoice text: {{doc.text}}\nCall: {{hear.text}}"),
        _node("out", "output")],
        "edges": [_edge("in", "doc"), _edge("in", "hear"), _edge("doc", "join"), _edge("hear", "join"),
                  _edge("join", "out")]}
    run = _owned_run(db, make_run, graph, owner, {"artifacts": {"invoice": pdf, "call": wav}})
    execute_run(db, run)
    assert run.status == "completed", run.error_message
    out = run.output_json
    assert out["type"] == "agent_output"
    assert "INV-2048" in out["input"]["doc"]["text"] and out["input"]["hear"]["language"] == "en"
    assert overlap["seen"], "document and transcribe branches should run concurrently"


def test_wrong_kind_fails_the_step_with_a_pointer(env, make_run):
    db = env["db"]
    owner = make_owner(db)
    wav = store_artifact(db, env["root"], owner, b"RIFF-call", kind="audio", media_type="audio/wav")
    graph = {"nodes": [_node("in", "input"), _node("see", "vision", artifacts="call"), _node("out", "output")],
             "edges": [_edge("in", "see"), _edge("see", "out")]}
    run = _owned_run(db, make_run, graph, owner, {"artifacts": {"call": wav}})
    execute_run(db, run)
    assert run.status == "failed" and "use a transcribe node first" in (run.error_message or "")


@pytest.mark.skipif(not __import__("shutil").which(get_settings().tesseract_cmd), reason="tesseract not installed")
def test_parallel_branches_share_one_ocr_pass(env, make_run, monkeypatch):
    db = env["db"]
    owner = make_owner(db)
    scan = store_artifact(db, env["root"], owner, samples.scanned_pdf([["Manifest 7781", "Pallets: 12"]]),
                          kind="document", media_type="application/pdf", metadata={"page_count": 1})
    calls: list[int] = []
    lock = threading.Lock()
    real = ocr.ocr_png

    def counting(png, **kw):
        with lock:
            calls.append(1)
        return real(png, **kw)
    monkeypatch.setattr(ocr, "ocr_png", counting)
    graph = {"nodes": [_node("in", "input"), _node("a", "document", artifacts="scan"),
                       _node("b", "document", artifacts="scan"), _node("out", "output")],
             "edges": [_edge("in", "a"), _edge("in", "b"), _edge("a", "out"), _edge("b", "out")]}
    run = _owned_run(db, make_run, graph, owner, {"artifacts": {"scan": scan}})
    execute_run(db, run)
    assert run.status == "completed", run.error_message
    assert len(calls) == 1  # the second branch waited and reused the first's OCR
    assert "7781" in run.output_json["a"]["text"] and run.output_json["a"]["text"] == run.output_json["b"]["text"]

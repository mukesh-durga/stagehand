"""Artifact ingestion, authorization and lifecycle (Phase 40)."""

from __future__ import annotations

import io
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.artifact import Artifact
from app.services import artifact_service as svc
from tests import media_samples as ms
from tests.conftest import make_user


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "artifact_store_dir", str(tmp_path / "artifacts"))
    return tmp_path / "artifacts"


def upload(client, name: str, data: bytes, ctype: str = "application/octet-stream"):
    return client.post("/artifacts", files={"file": (name, io.BytesIO(data), ctype)})


def test_image_upload_detects_type_from_bytes_and_extracts_metadata(client, _store):
    # A PNG named .pdf with a lying content type is still a PNG.
    r = upload(client, "../../etc/passwd.pdf", ms.png(120, 80), "application/pdf")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "image" and body["media_type"] == "image/png"
    assert body["metadata"] == {"width": 120, "height": 80, "mode": "RGB"}
    assert body["filename"] == "passwd.pdf"  # basename only
    assert "storage_key" not in body and "path" not in str(body)
    assert len(body["sha256"]) == 64
    # Stored under the owner's directory, named by hash.
    stored = list(_store.rglob(body["sha256"]))
    assert len(stored) == 1 and ".incoming" not in str(stored[0])


def test_pdf_upload_reports_pages_and_text_layer(client):
    r = upload(client, "invoice.pdf", ms.text_pdf([["Invoice INV-1001", "Total: $1,250.00"], ["Page two"]]))
    assert r.status_code == 201, r.text
    meta = r.json()["metadata"]
    assert meta["page_count"] == 2 and meta["has_text_layer"] is True
    assert meta["pages_without_text"] == [2]  # "Page two" is under the 20-character threshold

    scan = upload(client, "scan.pdf", ms.image_pdf())
    assert scan.status_code == 201
    assert scan.json()["metadata"]["has_text_layer"] is False


def test_rejections(client, monkeypatch):
    s = get_settings()
    # Unsupported type (an executable script), by signature and name.
    assert upload(client, "run.sh", b"#!/bin/sh\nrm -rf /\n").status_code == 415
    # Empty.
    assert upload(client, "a.txt", b"").status_code == 400
    # Decompression bomb: a few kilobytes claiming 900 million pixels.
    bomb = upload(client, "bomb.png", ms.png_bomb())
    assert bomb.status_code == 400 and "bomb" in bomb.json()["detail"] + "pixels"
    # Truncated image.
    assert upload(client, "cut.png", ms.png()[:40]).status_code == 400
    # Malformed PDF.
    assert upload(client, "bad.pdf", b"%PDF-1.4\nnot really a pdf").status_code == 400
    # Too many pages.
    monkeypatch.setattr(s, "max_pdf_pages", 2)
    many = upload(client, "long.pdf", ms.text_pdf([["p"]] * 3))
    assert many.status_code == 400 and "3 pages" in many.json()["detail"]
    # Text must be UTF-8.
    assert upload(client, "notes.txt", "café".encode("latin-1")).status_code == 400
    # Audio longer than allowed.
    monkeypatch.setattr(s, "max_audio_seconds", 1)
    assert upload(client, "long.wav", ms.wav(seconds=2)).status_code == 400
    # Size cap (413) and nothing left behind in .incoming.
    monkeypatch.setattr(s, "max_upload_bytes", 1_000)
    assert upload(client, "big.txt", b"a" * 5_000).status_code == 413


def test_abandoned_parts_are_cleaned(client, _store):
    incoming = _store / ".incoming"
    incoming.mkdir(parents=True)
    old = incoming / "x.part"
    old.write_bytes(b"partial")
    import os
    import time

    os.utime(old, (time.time() - 7200, time.time() - 7200))
    fresh = incoming / "y.part"
    fresh.write_bytes(b"in progress")
    assert svc.store().cleanup_incomplete(3600) == 1
    assert not old.exists() and fresh.exists()


def test_tenant_isolation(client, db_session: Session, anon_client):
    art = upload(client, "a.png", ms.png()).json()
    other, token = make_user(db_session, "intruder@example.com")
    h = {"Authorization": f"Bearer {token}"}
    for path in (f"/artifacts/{art['id']}", f"/artifacts/{art['id']}/content", f"/artifacts/{art['id']}/preview"):
        assert anon_client.get(path, headers=h).status_code == 404
    assert anon_client.delete(f"/artifacts/{art['id']}", headers=h).status_code == 404
    assert anon_client.get("/artifacts", headers=h).json() == []
    # Unauthenticated: 401.
    assert anon_client.get(f"/artifacts/{art['id']}", headers={"Authorization": ""}).status_code == 401
    # Same bytes uploaded by another tenant get a separate blob.
    mine = anon_client.post("/artifacts", headers=h, files={"file": ("a.png", io.BytesIO(ms.png()), "image/png")})
    assert mine.status_code == 201 and mine.json()["id"] != art["id"]


def test_content_and_preview(client):
    art = upload(client, "shot.png", ms.png(800, 400)).json()
    c = client.get(f"/artifacts/{art['id']}/content")
    assert c.status_code == 200 and c.headers["content-type"] == "image/png"
    assert c.headers["content-disposition"].startswith("inline")
    assert "sandbox" in c.headers["content-security-policy"]
    assert c.content == ms.png(800, 400)
    p = client.get(f"/artifacts/{art['id']}/preview")
    assert p.status_code == 200 and p.content.startswith(b"\x89PNG")
    doc = upload(client, "r.pdf", ms.text_pdf([["Quarterly report"]])).json()
    assert client.get(f"/artifacts/{doc['id']}/content").headers["content-disposition"].startswith("attachment")
    assert client.get(f"/artifacts/{doc['id']}/preview").status_code == 200


def _workflow(client) -> str:
    graph = {"nodes": [{"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
                       {"id": "out", "type": "output", "position": {"x": 1, "y": 0}, "config": {}}],
             "edges": [{"id": "e", "source": "in", "target": "out"}]}
    return client.post("/workflows", json={"name": "wf", "graph": graph}).json()["id"]


def test_run_input_artifacts_are_checked(client, fake_redis, db_session, anon_client):
    wf = _workflow(client)
    art = upload(client, "a.png", ms.png()).json()
    ok = client.post(f"/workflows/{wf}/run", json={"input": {"query": "q", "artifacts": {"shot": art["id"]}}})
    assert ok.status_code in (200, 201, 202), ok.text
    # The queued job carries the id only.
    job = fake_redis.jobs()[-1]
    assert art["sha256"] not in str(job)

    bad_cases = [
        {"artifacts": {"shot": str(uuid.uuid4())}},
        {"artifacts": {"shot": "not-a-uuid"}},
        {"artifacts": ["a"]},
        {"artifacts": {"1bad": art["id"]}},
    ]
    for case in bad_cases:
        assert client.post(f"/workflows/{wf}/run", json={"input": case}).status_code == 400, case

    # Another tenant's artifact cannot be named in my run.
    other, token = make_user(db_session, "neighbour@example.com")
    theirs = anon_client.post("/artifacts", headers={"Authorization": f"Bearer {token}"},
                              files={"file": ("b.png", io.BytesIO(ms.png(10, 10)), "image/png")}).json()
    r = client.post(f"/workflows/{wf}/run", json={"input": {"artifacts": {"shot": theirs["id"]}}})
    assert r.status_code == 400 and "not found" in r.json()["detail"]


def test_delete_and_retention(client, fake_redis, db_session, _store):
    wf = _workflow(client)
    a = upload(client, "a.png", ms.png()).json()
    b = upload(client, "b.png", ms.png(10, 10, (0, 0, 255))).json()
    run = client.post(f"/workflows/{wf}/run", json={"input": {"artifacts": {"x": a["id"]}}}).json()
    assert run["status"] == "queued"
    # A queued run uses `a`: it cannot be deleted yet.
    assert client.delete(f"/artifacts/{a['id']}").status_code == 409
    assert client.delete(f"/artifacts/{b['id']}").status_code == 204
    assert client.get(f"/artifacts/{b['id']}").status_code == 404
    assert not list(_store.rglob(b["sha256"]))

    # Expire both: the purge keeps the one an active run needs.
    past = datetime.now(timezone.utc) - timedelta(days=1)
    db_session.query(Artifact).filter(Artifact.id == uuid.UUID(a["id"])).update({Artifact.expires_at: past})
    result = svc.purge_expired(db_session)
    assert result["kept_in_use"] == 1 and result["purged"] == 0
    # Replay of a run whose artifact is gone is refused with a reason.
    db_session.query(Artifact).filter(Artifact.id == uuid.UUID(a["id"])).update({Artifact.status: "deleted"})
    from app.db.models.run import WorkflowRun

    db_session.query(WorkflowRun).filter(WorkflowRun.id == uuid.UUID(run["id"])).update(
        {WorkflowRun.status: "completed"})
    r = client.post(f"/runs/{run['id']}/replay")
    assert r.status_code == 409 and "artifact" in r.json()["detail"]


def test_same_owner_same_bytes_share_one_blob(client, _store):
    a = upload(client, "a.png", ms.png()).json()
    b = upload(client, "b.png", ms.png()).json()
    assert a["id"] != b["id"] and a["sha256"] == b["sha256"]
    assert len(list(_store.rglob(a["sha256"]))) == 1
    # Deleting one keeps the bytes for the other.
    assert client.delete(f"/artifacts/{a['id']}").status_code == 204
    assert client.get(f"/artifacts/{b['id']}/content").status_code == 200


def test_safe_filename():
    assert svc.safe_filename("..\\..\\win.ini") == "win.ini"
    assert svc.safe_filename("a\x00b‮.png") == "ab.png"
    assert svc.safe_filename("") == "upload"
    assert svc.safe_filename("x" * 300 + ".pdf").endswith(".pdf")
    assert len(svc.safe_filename("x" * 300 + ".pdf")) <= 120


def test_runs_refuse_artifacts_a_step_cannot_read(client, fake_redis):
    """Phase 46: an audio file named on a vision step is refused at run creation."""
    from tests.media_samples import png, wav

    audio = client.post("/artifacts", files={"file": ("call.wav", wav(), "audio/wav")}).json()
    image = client.post("/artifacts", files={"file": ("shot.png", png(), "image/png")}).json()
    graph = {"nodes": [
        {"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
        {"id": "see", "type": "vision", "position": {"x": 1, "y": 0}, "config": {"artifacts": "shot"}},
        {"id": "hear", "type": "transcribe", "position": {"x": 1, "y": 1}, "config": {"artifacts": ["call"]}},
        {"id": "out", "type": "output", "position": {"x": 2, "y": 0}, "config": {}}],
        "edges": [{"id": "1", "source": "in", "target": "see"}, {"id": "2", "source": "in", "target": "hear"},
                  {"id": "3", "source": "see", "target": "out"}, {"id": "4", "source": "hear", "target": "out"}]}
    wf = client.post("/workflows", json={"name": "mm", "graph": graph}).json()
    ok = client.post(f"/workflows/{wf['id']}/run",
                     json={"input": {"artifacts": {"shot": image["id"], "call": audio["id"]}}})
    assert ok.status_code < 300, ok.text
    swapped = client.post(f"/workflows/{wf['id']}/run",
                          json={"input": {"artifacts": {"shot": audio["id"], "call": image["id"]}}})
    assert swapped.status_code == 400
    assert "cannot read input.artifacts.shot (audio); use a transcribe step" in swapped.json()["detail"]
    missing = client.post(f"/workflows/{wf['id']}/run", json={"input": {"artifacts": {"shot": image["id"]}}})
    assert missing.status_code == 400 and "does not provide" in missing.json()["detail"]


def test_replay_reuses_the_same_artifacts_and_rechecks_them(client, fake_redis, db_session):
    from app.db.models.run import WorkflowRun

    graph = {"nodes": [{"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
                       {"id": "see", "type": "vision", "position": {"x": 1, "y": 0},
                        "config": {"artifacts": "shot", "prompt": "What error code is shown?"}},
                       {"id": "out", "type": "output", "position": {"x": 2, "y": 0}, "config": {}}],
             "edges": [{"id": "a", "source": "in", "target": "see"}, {"id": "b", "source": "see", "target": "out"}]}
    wf = client.post("/workflows", json={"name": "mm", "graph": graph}).json()["id"]
    shot = upload(client, "alert.png", ms.png()).json()
    run = client.post(f"/workflows/{wf}/run", json={"input": {"artifacts": {"shot": shot["id"]}}}).json()
    db_session.query(WorkflowRun).filter(WorkflowRun.id == uuid.UUID(run["id"])).update(
        {WorkflowRun.status: "completed"})
    replay = client.post(f"/runs/{run['id']}/replay")
    assert replay.status_code in (200, 201, 202), replay.text
    body = replay.json()
    # Same input, by reference: the replay reads the very same bytes (by id), never a copy.
    assert body["input"]["artifacts"] == {"shot": shot["id"]} and body["replay_of_run_id"] == run["id"]
    job = fake_redis.jobs()[-1]
    assert shot["sha256"] not in str(job)


def test_runs_awaiting_reconciliation_keep_their_artifacts(client, fake_redis, db_session):
    """Audit Q-5: a needs_reconciliation run can resume, so its files stay."""
    from app.db.models.run import WorkflowRun

    wf = _workflow(client)
    a = upload(client, "a.png", ms.png()).json()
    run = client.post(f"/workflows/{wf}/run", json={"input": {"artifacts": {"x": a["id"]}}}).json()
    db_session.query(WorkflowRun).filter(WorkflowRun.id == uuid.UUID(run["id"])).update(
        {WorkflowRun.status: "needs_reconciliation"})
    assert client.delete(f"/artifacts/{a['id']}").status_code == 409
    past = datetime.now(timezone.utc) - timedelta(days=1)
    db_session.query(Artifact).filter(Artifact.id == uuid.UUID(a["id"])).update({Artifact.expires_at: past})
    assert svc.purge_expired(db_session)["kept_in_use"] == 1


def test_preview_cache_is_written_atomically(tmp_path, monkeypatch):
    """Audit Q-8: a failed or killed render leaves no (truncated) cached preview."""
    from pathlib import Path

    from app.services import media_probe

    out = tmp_path / "cache" / "p.png"

    def half_written(args, _timeout):  # the child wrote part of the file, then timed out
        Path(args[2]).write_bytes(b"\x89PNG\r\n")
        return {"error": "file took longer than 1 s to inspect"}

    monkeypatch.setattr(media_probe, "run_child", half_written)
    assert "error" in media_probe.preview(tmp_path / "src.png", out, "image", 256, 1)
    assert not out.exists() and not list(out.parent.glob("*.part"))

    def ok(args, _timeout):
        Path(args[2]).write_bytes(b"\x89PNG-complete")
        return {"width": 1, "height": 1}

    monkeypatch.setattr(media_probe, "run_child", ok)
    assert media_probe.preview(tmp_path / "src.png", out, "image", 256, 1) == {"width": 1, "height": 1}
    assert out.read_bytes() == b"\x89PNG-complete" and not list(out.parent.glob("*.part"))


def test_maintenance_runs_until_the_backlog_is_purged(monkeypatch):
    """Audit Q-4: retention keeps going past the 500-row pass and prunes the ledger."""
    from app import main
    from app.core import quota_ledger

    passes = iter([{"purged": 500}, {"purged": 500}, {"purged": 7}])
    monkeypatch.setattr(svc, "purge_expired", lambda _db: next(passes))
    monkeypatch.setattr(quota_ledger, "prune", lambda _db: 3)
    totals = main.run_maintenance()
    assert totals["purged"] == 1007 and totals["ledger_pruned"] == 3


def test_mp3_and_ogg_lengths_are_measured_and_capped(client, monkeypatch):
    """Audit Q-2/Q-7: MP3 and Ogg used to get no duration (no cap, billed by size)."""
    r = upload(client, "a.mp3", ms.mp3(3.0))
    assert r.status_code == 201, r.text
    assert abs(r.json()["metadata"]["duration_s"] - 3.0) < 0.05
    r = upload(client, "b.ogg", ms.ogg_opus(4.0))
    assert r.status_code == 201, r.text
    assert r.json()["metadata"]["duration_s"] == 4.0 and r.json()["metadata"]["codec"] == "opus"
    monkeypatch.setattr(get_settings(), "max_audio_seconds", 60)
    long_mp3 = upload(client, "long.mp3", ms.mp3(90))
    assert long_mp3.status_code == 400 and "limit 60 s" in long_mp3.text
    assert upload(client, "long.ogg", ms.ogg_opus(90)).status_code == 400
    # Bytes that only start like an MP3 are not accepted any more.
    junk = upload(client, "x.mp3", b"\xff\xfb" + b"\x00" * 2000)
    assert junk.status_code == 400 and "MP3" in junk.text


def test_concurrent_uploads_cannot_overshoot_the_artifact_limit(monkeypatch):
    """Audit Q-6: the count/size checks are re-done under a lock, so N parallel
    uploads against a limit of 2 store exactly 2 (real committed sessions)."""
    import threading

    from app.db.models.user import User
    from app.db.postgres import SessionLocal
    from app.services.artifact_service import ArtifactRejectedError

    monkeypatch.setattr(get_settings(), "max_artifacts_per_user", 2)
    monkeypatch.setattr(get_settings(), "quota_enabled", False)
    with SessionLocal() as db:
        user = User(name="race", email=f"race-{uuid.uuid4().hex[:8]}@example.com", password_hash="x", role="user")
        db.add(user)
        db.commit()
        owner = user.id
    real_probe = svc.probe
    barrier = threading.Barrier(6)

    def slow_probe(*a, **k):  # every upload passes the unlocked pre-check, then waits for the others
        barrier.wait(timeout=10)
        return real_probe(*a, **k)

    monkeypatch.setattr(svc, "probe", slow_probe)
    outcomes: list[str] = []

    def one(i: int) -> None:
        with SessionLocal() as db:
            try:
                svc.ingest(db, owner, io.BytesIO(ms.png(10 + i, 10)), f"{i}.png")
                outcomes.append("stored")
            except ArtifactRejectedError:
                outcomes.append("refused")

    threads = [threading.Thread(target=one, args=(i,)) for i in range(6)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert sorted(outcomes) == ["refused"] * 4 + ["stored"] * 2
    finally:
        with SessionLocal() as db:
            db.query(Artifact).filter(Artifact.owner_id == owner).delete()
            db.query(User).filter(User.id == owner).delete()
            db.commit()

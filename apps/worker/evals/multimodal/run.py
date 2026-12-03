"""Run the multimodal evaluation against the real local models (Phase 47).

    cd apps/worker && MODEL_PROVIDER=ollama STRONG_MODEL_NAME=qwen2.5:3b \\
        .venv/bin/python -m evals.multimodal.run [--only ocr,invoices,vision,asr,retrieval]

Each task runs through the same node executors a workflow uses (document,
vision, transcribe, retrieve), on the committed synthetic set in ``data/``.
Database writes happen in one transaction that is rolled back at the end, so
the run leaves nothing behind. Models are grouped by task and unloaded after
each group (``keep_alive=0``) so at most two small models are resident.

Output: ``results/<UTC timestamp>/raw.jsonl`` (one line per item, with the
model's actual output), ``summary.json`` and ``summary.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import text

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"

FIELDS = [
    {"name": "invoice_number", "type": "string", "description": "the invoice's own number, e.g. INV-1234"},
    {"name": "total", "type": "number", "description": "the total amount due"},
    {"name": "date", "type": "date", "description": "the invoice date"},
    {"name": "po_number", "type": "string", "description": "the purchase order number, if one is printed"},
]


class Harness:
    def __init__(self, db: Any, root: Path) -> None:
        from worker import artifacts
        from worker.models import Artifact

        self.db, self.root, self.Artifact = db, root, Artifact
        lock = threading.RLock()

        @contextmanager
        def factory():  # type: ignore[no-untyped-def]
            with lock:
                yield db
                db.flush()
        artifacts.session_factory = factory
        self.owner = uuid.uuid4()
        db.execute(text("INSERT INTO users (id, name, email, password_hash, role) VALUES (:i, 'eval', :e, 'x', 'user')"),
                   {"i": self.owner, "e": f"eval-{self.owner}@stagehand.invalid"})

    def store(self, name: str, kind: str, media_type: str, metadata: dict[str, Any] | None = None) -> str:
        data = (DATA / name).read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        key = f"{self.owner}/{sha[:2]}/{sha}"
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        art = self.Artifact(id=uuid.uuid4(), owner_id=self.owner, kind=kind, media_type=media_type, filename=name,
                            size_bytes=len(data), sha256=sha, status="ready", metadata_json=metadata or {},
                            storage_key=key, source="upload")
        self.db.add(art)
        self.db.flush()
        return str(art.id)

    def context(self, artifacts_: dict[str, str]):  # type: ignore[no-untyped-def]
        from worker.engine.context import ExecutionContext
        from worker.engine.trace_emitter import TraceEmitter

        return ExecutionContext(run_id=str(uuid.uuid4()), workflow_id="eval", workflow_version_id="eval",
                                input={"artifacts": artifacts_}, run_config={}, max_steps=50,
                                max_runtime_seconds=900, max_cost_usd=0.0, emitter=TraceEmitter("eval", "eval", "eval"),
                                owner_id=str(self.owner))


def _timed(fn):  # type: ignore[no-untyped-def]
    start = time.monotonic()
    try:
        return fn(), None, int((time.monotonic() - start) * 1000)
    except Exception as exc:  # noqa: BLE001 - an error is a recorded failure, not a crash
        return None, f"{type(exc).__name__}: {str(exc)[:300]}", int((time.monotonic() - start) * 1000)


def _model_tokens(ctx: Any) -> dict[str, Any]:
    done = [e for e in ctx.emitter.events if e.event_type == "model_completed"]
    return {"models": sorted({e.model_name for e in done}), "input_tokens": sum(e.input_tokens for e in done),
            "output_tokens": sum(e.output_tokens for e in done), "model_latency_ms": sum(e.latency_ms for e in done)}


def _unload(*models: str) -> None:
    from worker.ai.providers.ollama_provider import OllamaProvider
    from worker.config import get_settings

    prov = OllamaProvider(get_settings().ollama_base_url, timeout_s=60)
    for m in models:
        try:
            prov._post("/api/generate", {"model": m, "keep_alive": 0})
        except Exception:  # noqa: BLE001
            pass


def run_ocr(h: Harness, refs: dict[str, Any]) -> list[dict[str, Any]]:
    from worker.media import metrics
    from worker.media.ocr import ocr_png

    rows = []
    for item in refs["ocr"]:
        out, err, ms = _timed(lambda i=item: ocr_png((DATA / i["file"]).read_bytes()))
        rows.append({"task": "ocr", "id": item["id"], "variant": item["variant"], "latency_ms": ms, "error": err,
                     "output": out and out["text"], "confidence": out and out["mean_confidence"],
                     "cer": None if out is None else round(metrics.cer(item["reference"], out["text"]), 4)})
    return rows


def run_invoices(h: Harness, refs: dict[str, Any], modes: list[str]) -> list[dict[str, Any]]:
    from worker.engine.nodes.document_node import DocumentNode
    from worker.media import metrics

    rows = []
    for item in refs["invoices"]:
        aid = h.store(item["file"], "document", "application/pdf", {"page_count": item["pages"]})
        for mode in modes:
            ctx = h.context({"invoice": aid})
            cfg = {"mode": mode, "fields": FIELDS, "maxTokens": 256, "timeoutMs": 240000}
            out, err, ms = _timed(lambda c=ctx, k=cfg: DocumentNode().execute(
                {"id": "doc", "type": "document", "config": k}, c, c.input))
            row = {"task": "invoice", "id": item["id"], "mode": mode, "scanned": item["scanned"], "latency_ms": ms,
                   "error": err, **_model_tokens(ctx)}
            if out is not None:
                acc = metrics.field_accuracy(item["fields"], out.get("fields"))
                present = [k for k, v in item["fields"].items() if v is not None and acc["fields"][k]]
                row.update(extracted=out.get("fields"), field_accuracy=round(acc["accuracy"], 4),
                           fields_correct=acc["fields"], fabricated=acc["fabricated"],
                           evidence_located=sum(1 for k in present if (out.get("evidence") or {}).get(k, {}).get("found")),
                           evidence_expected=len(present), needs_review=out.get("needs_review"),
                           review_reasons=out.get("review_reasons"), conflicts=out.get("conflicts"),
                           page_methods=[d["methods"] for d in out.get("documents", [])])
            rows.append(row)
    return rows


def run_vision(h: Harness, refs: dict[str, Any]) -> list[dict[str, Any]]:
    from worker.engine.nodes.vision_node import VisionNode

    rows = []
    for item in refs["vision_qa"]:
        aid = h.store(item["file"], "image", "image/png")
        from PIL import Image

        with Image.open(DATA / item["file"]) as im:
            w, hgt = im.size
        h.db.execute(text("UPDATE artifacts SET metadata_json = CAST(:m AS jsonb) WHERE id = :i"),
                     {"m": json.dumps({"width": w, "height": hgt}), "i": aid})
        ctx = h.context({"image": aid})
        out, err, ms = _timed(lambda c=ctx, q=item["question"]: VisionNode().execute(
            {"id": "see", "type": "vision", "config": {"prompt": q, "maxTokens": 32, "timeoutMs": 240000}},
            c, c.input))
        answer = (out or {}).get("text", "") or ""
        norm = answer.strip().strip(".").lower()
        rows.append({"task": "vision_qa", "id": item["id"], "question": item["question"], "expected": item["answer"],
                     "output": answer, "latency_ms": ms, "error": err, **_model_tokens(ctx),
                     "exact": norm == item["answer"].lower(), "contains": item["answer"].lower() in norm})
    return rows


def run_asr(h: Harness, refs: dict[str, Any]) -> list[dict[str, Any]]:
    from worker.engine.nodes.transcribe_node import TranscribeNode
    from worker.media import metrics

    rows = []
    for item in refs["asr"]:
        import wave

        with wave.open(str(DATA / item["file"])) as wf:
            dur = wf.getnframes() / wf.getframerate()
        aid = h.store(item["file"], "audio", "audio/wav", {"duration_s": round(dur, 2)})
        ctx = h.context({"call": aid})
        out, err, ms = _timed(lambda c=ctx: TranscribeNode().execute(
            {"id": "hear", "type": "transcribe", "config": {}}, c, c.input))
        rows.append({"task": "asr", "id": item["id"], "voice": item["voice"], "audio_seconds": round(dur, 2),
                     "reference": item["reference"], "output": out and out["text"], "language": out and out["language"],
                     "latency_ms": ms, "error": err,
                     "wer": None if out is None else round(metrics.wer(item["reference"], out["text"]), 4),
                     "real_time_factor": round(ms / 1000 / dur, 3) if dur else None})
    return rows


def run_retrieval(h: Harness, refs: dict[str, Any]) -> list[dict[str, Any]]:
    from worker.engine.nodes.retrieve_node import RetrieveNode

    spec = refs["retrieval"]
    names = {}
    for d in spec["documents"]:
        names[d["name"]] = h.store(d["file"], "document", "application/pdf", {"page_count": d["pages"]})
    by_id = {v: k for k, v in names.items()}
    rows = []
    for q in spec["queries"]:
        ctx = h.context(names)
        out, err, ms = _timed(lambda c=ctx, qq=q["query"]: RetrieveNode().execute(
            {"id": "find", "type": "retrieve", "config": {"query": qq, "topK": 3, "minScore": 0.0}}, c, c.input))
        ranked = [(by_id.get(r["artifact_id"]), r["page"], r["score"]) for r in (out or {}).get("results", [])]
        rel = (q["relevant"]["document"], q["relevant"]["page"])
        rank = next((i + 1 for i, (d, p, _) in enumerate(ranked) if (d, p) == rel), None)
        rows.append({"task": "retrieval", "query": q["query"], "relevant": rel, "ranked": ranked, "latency_ms": ms,
                     "error": err, "hit_at_1": rank == 1, "hit_at_3": rank is not None and rank <= 3,
                     "reciprocal_rank": round(1 / rank, 4) if rank else 0.0})
    return rows


def _mean(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 4) if xs else None


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    ocr = [r for r in rows if r["task"] == "ocr"]
    if ocr:
        out["ocr"] = {"items": len(ocr), "mean_cer": _mean([r["cer"] for r in ocr]),
                      "max_cer": max((r["cer"] for r in ocr if r["cer"] is not None), default=None),
                      "errors": sum(1 for r in ocr if r["error"]), "mean_latency_ms": _mean([r["latency_ms"] for r in ocr])}
    inv = [r for r in rows if r["task"] == "invoice"]
    if inv:
        out["invoices"] = {}
        for mode in sorted({r["mode"] for r in inv}):
            rs = [r for r in inv if r["mode"] == mode]
            absent = sum(1 for r in rs for k, v in _expected(r).items() if v is None)
            out["invoices"][mode] = {
                "items": len(rs), "errors": sum(1 for r in rs if r["error"]),
                "field_accuracy": _mean([r.get("field_accuracy") for r in rs]),
                "field_accuracy_native": _mean([r.get("field_accuracy") for r in rs if not r["scanned"]]),
                "field_accuracy_scanned": _mean([r.get("field_accuracy") for r in rs if r["scanned"]]),
                "fabricated_fields": sum(len(r.get("fabricated") or []) for r in rs), "absent_fields": absent,
                "evidence_located": f"{sum(r.get('evidence_located', 0) for r in rs)}/"
                                    f"{sum(r.get('evidence_expected', 0) for r in rs)}",
                "flagged_for_review": sum(1 for r in rs if r.get("needs_review")),
                "mean_latency_ms": _mean([r["latency_ms"] for r in rs])}
    vq = [r for r in rows if r["task"] == "vision_qa"]
    if vq:
        out["vision_qa"] = {"items": len(vq), "exact_match": _mean([float(r["exact"]) for r in vq]),
                            "answer_contained": _mean([float(r["contains"]) for r in vq]),
                            "errors": sum(1 for r in vq if r["error"]),
                            "mean_latency_ms": _mean([r["latency_ms"] for r in vq]),
                            "mean_input_tokens": _mean([r.get("input_tokens") for r in vq])}
    asr = [r for r in rows if r["task"] == "asr"]
    if asr:
        out["asr"] = {"items": len(asr), "mean_wer": _mean([r["wer"] for r in asr]),
                      "max_wer": max((r["wer"] for r in asr if r["wer"] is not None), default=None),
                      "language_correct": sum(1 for r in asr if r["language"] == "en"),
                      "mean_real_time_factor": _mean([r["real_time_factor"] for r in asr]),
                      "errors": sum(1 for r in asr if r["error"])}
    ret = [r for r in rows if r["task"] == "retrieval"]
    if ret:
        out["retrieval"] = {"queries": len(ret), "hit_at_1": _mean([float(r["hit_at_1"]) for r in ret]),
                            "recall_at_3": _mean([float(r["hit_at_3"]) for r in ret]),
                            "mrr": _mean([r["reciprocal_rank"] for r in ret]),
                            "errors": sum(1 for r in ret if r["error"]),
                            "mean_latency_ms": _mean([r["latency_ms"] for r in ret])}
    return out


_REFS: dict[str, Any] = {}


def _expected(row: dict[str, Any]) -> dict[str, Any]:
    return next(i["fields"] for i in _REFS["invoices"] if i["id"] == row["id"])


def _host() -> dict[str, Any]:
    from worker.ai.providers.ollama_provider import OllamaProvider
    from worker.ai.probe import _ram_gb
    from worker.config import get_settings

    s = get_settings()
    prov = OllamaProvider(s.ollama_base_url, timeout_s=10)
    tags = {m["name"]: m.get("digest", "")[:12] for m in prov.list_models()}
    wanted = [s.strong_model_name, *s.vision_models, s.embedding_model_name]
    return {"machine": platform.machine(), "system": platform.system(), "ram_gb": _ram_gb(),
            "ollama_version": prov._get("/api/version").get("version"),
            "models": {m: tags.get(m) or tags.get(f"{m}:latest") for m in wanted if m},
            "whisper_model": s.whisper_model.name}


def markdown(summary: dict[str, Any], meta: dict[str, Any]) -> str:
    lines = [f"# Multimodal evaluation: {meta['started_at']}", "",
             f"Host: {meta['host']['machine']} {meta['host']['system']}, {meta['host']['ram_gb']} GB RAM, "
             f"Ollama {meta['host']['ollama_version']}. Models: "
             + ", ".join(f"{k} ({v})" for k, v in meta["host"]["models"].items()) + f", whisper.cpp {meta['host']['whisper_model']}.",
             "", "Synthetic, generated inputs with exact references (see `data/references.json`): this shows the "
             "pipeline and models working on clean inputs, not accuracy on real-world scans or recordings.", ""]
    for task, vals in summary.items():
        lines.append(f"## {task}")
        lines.append("")
        if task == "invoices":
            cols = ["items", "field_accuracy", "field_accuracy_native", "field_accuracy_scanned", "fabricated_fields",
                    "absent_fields", "evidence_located", "flagged_for_review", "errors", "mean_latency_ms"]
            lines.append("| mode | " + " | ".join(cols) + " |")
            lines.append("|---|" + "---|" * len(cols))
            for mode, v in vals.items():
                lines.append(f"| {mode} | " + " | ".join(str(v.get(c)) for c in cols) + " |")
        else:
            lines.append("| metric | value |")
            lines.append("|---|---|")
            lines.extend(f"| {k} | {v} |" for k, v in vals.items())
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="ocr,invoices,vision,asr,retrieval")
    ap.add_argument("--modes", default="auto,vision,combined", help="document modes for the invoice task")
    args = ap.parse_args(argv)
    only = set(args.only.split(","))

    from worker.config import get_settings
    from worker.db import SessionLocal

    s = get_settings()
    s.model_provider = "ollama"
    s.quota_enabled = False  # measuring models, not quotas
    refs = json.loads((DATA / "references.json").read_text())
    _REFS.update(refs)
    started = datetime.now(timezone.utc)
    out_dir = HERE / "results" / started.strftime("%Y%m%dT%H%M%SZ")
    meta = {"started_at": started.isoformat(timespec="seconds"), "host": _host(), "tasks": sorted(only),
            "invoice_modes": args.modes.split(",")}
    rows: list[dict[str, Any]] = []
    db = SessionLocal()
    try:
        with tempfile.TemporaryDirectory(prefix="stagehand-eval-") as tmp:
            s.artifact_store_dir = tmp
            h = Harness(db, Path(tmp))
            steps = [("ocr", lambda: run_ocr(h, refs), ()),
                     ("asr", lambda: run_asr(h, refs), ()),
                     ("retrieval", lambda: run_retrieval(h, refs), (s.embedding_model_name,)),
                     ("vision", lambda: run_vision(h, refs), tuple(s.vision_models)),
                     ("invoices", lambda: run_invoices(h, refs, args.modes.split(",")),
                      (s.strong_model_name, *s.vision_models))]
            for name, fn, models in steps:
                if name not in only:
                    continue
                t0 = time.monotonic()
                got = fn()
                rows.extend(got)
                print(f"{name}: {len(got)} items in {time.monotonic() - t0:.1f} s")
                _unload(*models)
    finally:
        db.rollback()
        db.close()
    meta["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    summary = summarize(rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "raw.jsonl").write_text("".join(json.dumps(r, default=str) + "\n" for r in rows))
    (out_dir / "summary.json").write_text(json.dumps({"meta": meta, "summary": summary}, indent=2) + "\n")
    (out_dir / "summary.md").write_text(markdown(summary, meta) + "\n")
    print(json.dumps(summary, indent=2))
    print(f"wrote {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

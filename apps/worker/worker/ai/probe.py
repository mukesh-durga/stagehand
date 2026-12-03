"""Probe models and processors with real calls; record what actually works.

    cd apps/worker
    .venv/bin/python -m worker.ai.probe            # configured roles
    .venv/bin/python -m worker.ai.probe --all      # every installed Ollama model

Writes ``worker/ai/data/capability_probes.json``. The capability registry
treats a capability as ``verified`` only when its probe here passed; a
failed probe makes it ineligible. Each probe has one fixed input with a
known answer (synthetic, generated in ``worker.media.samples``), so the
record says "this model did this once on this machine", not that it is
reliable: reliability is measured by the evaluation suite (evals/multimodal).

Models are probed one at a time and unloaded afterwards (``keep_alive=0``)
so a laptop never holds several large models at once.
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from worker.ai.capabilities import PROBES_PATH
from worker.ai.content import encode_image
from worker.config import get_settings
from worker.media import metrics, samples

PROBE_SPEECH = Path(__file__).with_name("data") / "probe_speech.wav"


def _ollama():  # type: ignore[no-untyped-def]
    from worker.ai.providers.ollama_provider import OllamaProvider

    s = get_settings()
    return OllamaProvider(s.ollama_base_url, timeout_s=300)


def _timed(fn):  # type: ignore[no-untyped-def]
    start = time.monotonic()
    try:
        passed, detail = fn()
    except Exception as exc:  # noqa: BLE001 - a crash is a failed probe
        passed, detail = False, f"{type(exc).__name__}: {str(exc)[:200]}"
    return {"passed": bool(passed), "detail": detail, "latency_ms": int((time.monotonic() - start) * 1000)}


def _chat(model: str, messages: list[dict[str, Any]], **kw: Any):  # type: ignore[no-untyped-def]
    images = kw.pop("images", None)
    loader = (lambda part: images[int(part.artifact_id)]) if images else None
    return _ollama().generate(model=model, messages=messages, temperature=0.0, max_tokens=kw.pop("max_tokens", 128),
                              seed=7, image_loader=loader, **kw)


def probe_text(model: str) -> dict[str, Any]:
    r: dict[str, Any] = {}
    r["text_generation"] = _timed(lambda: (
        lambda t: ("READY" in t.upper(), t[:80]))(_chat(model, [{"role": "user", "content": "Reply with exactly the word READY."}]).text))
    schema = {"type": "object", "properties": {"sum": {"type": "integer"}}, "required": ["sum"]}

    def structured():  # type: ignore[no-untyped-def]
        t = _chat(model, [{"role": "user", "content": "What is 17 + 25? Answer as JSON."}], format=schema).text
        return json.loads(t).get("sum") == 42, t[:80]
    r["structured_output"] = _timed(structured)

    def streaming():  # type: ignore[no-untyped-def]
        chunks: list[str] = []
        t = _chat(model, [{"role": "user", "content": "Count from one to five in words."}], stream=True,
                  on_token=chunks.append).text
        return len(chunks) >= 2 and bool(t.strip()), f"{len(chunks)} chunks"
    r["streaming"] = _timed(streaming)
    return r


def probe_tools(model: str) -> dict[str, Any]:
    tools = [{"type": "function", "function": {
        "name": "get_weather", "description": "Current weather for a city",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]

    def call():  # type: ignore[no-untyped-def]
        resp = _chat(model, [{"role": "user", "content": "What is the weather in Paris right now? Use the tool."}],
                     tools=tools)
        calls = resp.tool_calls or []
        ok = any(c["name"] == "get_weather" and "paris" in str(c["arguments"].get("city", "")).lower()
                 for c in calls)
        return ok, json.dumps(calls)[:120]
    return {"tool_calling": _timed(call)}


def probe_vision(model: str) -> dict[str, Any]:
    s = get_settings()
    shot = encode_image(samples.text_image(["Deployment failed", "CODE 7391", "Region: eu-west-1"],
                                           header=("ALERT", (200, 40, 40))), s.vision_max_image_side)
    circle = encode_image(samples.solid_shape("circle", (30, 80, 220)), s.vision_max_image_side)
    page = encode_image(_render(samples.text_pdf([["ACME Supplies Ltd", "Invoice number: INV-2048",
                                                   "Total due: $315.50"]])), s.vision_max_image_side)

    def ocr_like():  # type: ignore[no-untyped-def]
        t = _chat(model, [{"role": "user", "content": [
            {"type": "text", "text": "What number follows the word CODE in this image? Reply with the number only."},
            {"type": "image", "artifact_id": "0"}]}], images=[shot]).text
        return "7391" in t, t[:80]

    def scene():  # type: ignore[no-untyped-def]
        t = _chat(model, [{"role": "user", "content": [
            {"type": "text", "text": "Name the colour and the shape in this image, in two words."},
            {"type": "image", "artifact_id": "0"}]}], images=[circle]).text.lower()
        return "blue" in t and "circle" in t, t[:80]

    def document():  # type: ignore[no-untyped-def]
        schema = {"type": "object", "properties": {"invoice_number": {"type": "string"},
                                                    "total": {"type": "number"}},
                  "required": ["invoice_number", "total"]}
        t = _chat(model, [{"role": "user", "content": [
            {"type": "text", "text": "Extract the invoice number and the total due from this page as JSON."},
            {"type": "image", "artifact_id": "0"}]}], images=[page], format=schema).text
        d = json.loads(t)
        return d.get("invoice_number") == "INV-2048" and abs(float(d.get("total") or 0) - 315.5) < 0.01, t[:100]

    a, b = _timed(ocr_like), _timed(scene)
    return {
        "image_understanding": {"passed": a["passed"] and b["passed"],
                                "detail": f"text: {a['detail']} | scene: {b['detail']}",
                                "latency_ms": a["latency_ms"] + b["latency_ms"]},
        "document_processing": _timed(document),
    }


def _render(pdf: bytes) -> bytes:
    from worker.media.pdf import render_page_png

    return render_page_png(pdf, 1, dpi=150)


def probe_embedding(model: str) -> dict[str, Any]:
    from worker.media.embed import cosine

    def run():  # type: ignore[no-untyped-def]
        data = _ollama().embed(model, ["The invoice must be paid within thirty days.",
                                       "Payment terms: net 30 days from the invoice date.",
                                       "The cat slept on a warm windowsill."])
        v = data["embeddings"]
        related, unrelated = cosine(v[0], v[1]), cosine(v[0], v[2])
        return related > unrelated and len(v[0]) > 0, f"dims {len(v[0])}, related {related:.3f} > unrelated {unrelated:.3f}"
    return {"embedding": _timed(run)}


def probe_whisper() -> dict[str, Any]:
    from worker.media.audio import transcribe

    ref = "Please reset the password for my billing account before Friday"

    def run():  # type: ignore[no-untyped-def]
        # A packaged clip (scripts/fixtures/speech_fixtures.py), so the probe
        # also runs on Linux servers, which have no speech synthesiser.
        out = transcribe(PROBE_SPEECH)
        w = metrics.wer(ref, out["text"])
        return w <= 0.2 and out.get("language") == "en", f"WER {w:.2f}, language {out.get('language')}: {out['text'][:80]}"
    return {"audio_transcription": _timed(run)}


def probe_tesseract() -> dict[str, Any]:
    from worker.media.ocr import ocr_png

    ref = ["Shipping manifest 7781", "Pallets: 12 Weight: 940 kg"]

    def run():  # type: ignore[no-untyped-def]
        out = ocr_png(samples.text_image(ref, noise=0.001, rotate=0.5))
        c = metrics.cer("\n".join(ref), out["text"])
        return c <= 0.05, f"CER {c:.3f}, confidence {out['mean_confidence']}"
    return {"ocr": _timed(run)}


def probe_pdfium() -> dict[str, Any]:
    from worker.media.pdf import extract_pages

    def run():  # type: ignore[no-untyped-def]
        out = extract_pages(samples.text_pdf([["Purchase order PO-5521", "Amount: 1,200.00"]]), 5)
        t = out["pages"][0]["text"]
        return "PO-5521" in t and "1,200.00" in t, t[:80]
    r = run_named = _timed(run)
    return {"text_extraction": r, "document_processing": run_named}


def _unload(model: str) -> None:
    try:
        _ollama()._post("/api/generate", {"model": model, "keep_alive": 0})
    except Exception:  # noqa: BLE001
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--all", action="store_true", help="probe every installed Ollama model")
    ap.add_argument("--models", default="", help="comma-separated Ollama models to probe")
    ap.add_argument("--out", default=str(PROBES_PATH))
    args = ap.parse_args(argv)
    s = get_settings()
    prov = _ollama()
    installed = {m["name"]: m for m in prov.list_models()}
    wanted = [m.strip() for m in args.models.split(",") if m.strip()] or (
        list(installed) if args.all else
        [m for m in {s.cheap_model_name, s.strong_model_name, s.default_eval_model_name,
                     *s.vision_models, s.embedding_model_name} if m])
    out_path = Path(args.out)
    try:
        record = json.loads(out_path.read_text())
    except (OSError, ValueError):
        record = {"models": {}}
    version = prov._get("/api/version").get("version")
    record.update({
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "generator": "python -m worker.ai.probe",
        "host": {"machine": platform.machine(), "system": platform.system(),
                 "ram_gb": _ram_gb(), "ollama_version": version},
        "note": "One fixed synthetic input per capability with a known answer. "
                "A pass shows the capability works on this machine, not how reliably.",
    })
    for name in wanted:
        full = name if name in installed else f"{name}:latest" if f"{name}:latest" in installed else None
        if full is None:
            print(f"skip {name}: not installed")
            continue
        caps = set(prov.show(full).get("capabilities") or [])
        results: dict[str, Any] = {}
        if "completion" in caps:
            results.update(probe_text(full))
        if "tools" in caps:
            results.update(probe_tools(full))
        if "vision" in caps:
            results.update(probe_vision(full))
        if "embedding" in caps:
            results.update(probe_embedding(full))
        _unload(full)
        record["models"][full] = {"probed_at": record["generated_at"], "ollama_capabilities": sorted(caps),
                                  "digest": str(installed[full].get("digest") or "")[:12] or None,
                                  "results": results}
        print(full, {k: v["passed"] for k, v in results.items()})
    model = s.whisper_model
    for key, fn in ((f"whisper.cpp:{model.stem.removeprefix('ggml-')}", probe_whisper),
                    ("tesseract", probe_tesseract), ("pdfium", probe_pdfium)):
        results = fn()
        record["models"][key] = {"probed_at": record["generated_at"], "results": results}
        print(key, {k: v["passed"] for k, v in results.items()})
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    print(f"wrote {out_path}")
    return 0


def _ram_gb() -> float | None:
    try:
        out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, timeout=3, check=True)  # noqa: S603,S607
        return round(int(out.stdout) / 2**30, 1)
    except Exception:  # noqa: BLE001
        return None


if __name__ == "__main__":
    raise SystemExit(main())

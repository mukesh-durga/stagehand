"""Model and processor capability registry (Phase 39).

A capability has one of these states, and only some make a model eligible:

* ``verified``  - declared by the provider *and* a recorded probe of a real
  call passed (``data/capability_probes.json``, written by
  ``scripts/probe_capabilities.py``). Eligible.
* ``declared``  - the provider says so (Ollama ``/api/show``), no probe yet.
  Eligible for plain text generation only (what existing workflows already
  rely on); never for images, audio, embeddings or tool calls.
* ``failed``    - a probe ran and failed. Not eligible.
* ``simulated`` - the deterministic mock provider. Eligible only when the
  worker runs the mock provider (tests); never reported as real.

Capabilities: text_generation, image_understanding, document_processing,
audio_transcription, embedding, structured_output, tool_calling, streaming,
ocr, text_extraction.

Each worker computes its registry (what *it* can reach: Ollama models,
whisper.cpp, Tesseract, PDFium) and publishes it to Redis; the API merges the
live workers' views (``GET /models/capabilities``).
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from worker.config import Settings, get_settings

logger = logging.getLogger(__name__)

CAPABILITIES = (
    "text_generation", "image_understanding", "document_processing", "audio_transcription",
    "embedding", "structured_output", "tool_calling", "streaming", "ocr", "text_extraction",
)
# Ollama /api/show "capabilities" -> ours.
_OLLAMA_MAP = {
    "completion": ("text_generation", "structured_output", "streaming"),
    "vision": ("image_understanding",),
    "tools": ("tool_calling",),
    "embedding": ("embedding",),
}
PROBES_PATH = Path(__file__).with_name("data") / "capability_probes.json"
REGISTRY_PREFIX = "stagehand:capabilities:"


@dataclass
class ModelEntry:
    model: str
    provider: str  # ollama | mock | openai | whisper.cpp | tesseract | pdfium
    kind: str = "model"  # model | processor
    capabilities: dict[str, str] = field(default_factory=dict)
    input_modalities: list[str] = field(default_factory=list)
    output_modalities: list[str] = field(default_factory=list)
    context_length: int | None = None
    available: bool = False
    resources: dict[str, Any] = field(default_factory=dict)
    verified_at: str | None = None
    digest: str | None = None  # Ollama model digest (identifies the exact build)
    roles: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def state(self, capability: str) -> str | None:
        return self.capabilities.get(capability)

    def has(self, capability: str, *, allow_declared: bool = False, allow_simulated: bool = False) -> bool:
        st = self.capabilities.get(capability)
        if st == "verified":
            return True
        if st == "declared" and allow_declared:
            return True
        return st == "simulated" and allow_simulated

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_probes(path: Path = PROBES_PATH) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {"models": {}}


def _modalities(caps: dict[str, str]) -> tuple[list[str], list[str]]:
    usable = {c for c, st in caps.items() if st in ("verified", "declared", "simulated")}
    inputs, outputs = [], []
    if usable & {"text_generation", "embedding", "tool_calling"}:
        inputs.append("text")
    if "image_understanding" in usable:
        inputs.append("image")
    if usable & {"document_processing", "ocr", "text_extraction"}:
        inputs.append("document")
    if "audio_transcription" in usable:
        inputs.append("audio")
    if usable & {"text_generation", "audio_transcription", "ocr", "text_extraction"}:
        outputs.append("text")
    if "structured_output" in usable:
        outputs.append("structured")
    if "embedding" in usable:
        outputs.append("embedding")
    return sorted(set(inputs)), sorted(set(outputs))


def _apply_probes(entry: ModelEntry, probes: dict[str, Any]) -> None:
    rec = (probes.get("models") or {}).get(entry.model) or {}
    # Audit M-5: probes describe one build. If the model was re-pulled or
    # replaced under the same name, its results no longer apply: the model
    # keeps only what it declares until the probes are run again.
    probed, current = rec.get("digest"), entry.digest
    if probed and current and not current.startswith(probed):
        entry.notes.append(f"probe results are for build {probed}, installed build is {current[:12]}; "
                           "re-run scripts/probe_capabilities to verify it")
        return
    results = rec.get("results") or {}
    for cap, res in results.items():
        passed = bool((res or {}).get("passed"))
        if cap in entry.capabilities or cap == "document_processing":
            # A probe can confirm or refute a declared capability. A model
            # can gain document_processing only by passing its probe.
            entry.capabilities[cap] = "verified" if passed else "failed"
    if rec.get("probed_at"):
        entry.verified_at = rec["probed_at"]


# --- discovery ------------------------------------------------------------------

def _ollama_entries(settings: Settings, probes: dict[str, Any]) -> list[ModelEntry]:
    from worker.ai.providers.base import ModelProviderError
    from worker.ai.providers.ollama_provider import OllamaProvider

    prov = OllamaProvider(settings.ollama_base_url, timeout_s=5.0)
    try:
        installed = prov.list_models()
    except ModelProviderError as exc:
        logger.info("capability discovery: ollama unreachable (%s)", exc)
        return []
    out = []
    for m in installed:
        name = str(m.get("name") or m.get("model") or "")
        if not name:
            continue
        try:
            card = prov.show(name)
        except Exception:  # noqa: BLE001 - one bad card must not hide the others
            card = {}
        caps: dict[str, str] = {}
        for oc in card.get("capabilities") or []:
            for c in _OLLAMA_MAP.get(oc, ()):
                caps[c] = "declared"
        ctx = next((int(v) for k, v in (card.get("model_info") or {}).items()
                    if k.endswith(".context_length") and isinstance(v, int)), None)
        details = card.get("details") or m.get("details") or {}
        entry = ModelEntry(
            model=name, provider="ollama", capabilities=caps, context_length=ctx, available=True,
            digest=str(m.get("digest") or "") or None,
            resources={"size_bytes": m.get("size"), "parameter_size": details.get("parameter_size"),
                       "quantization": details.get("quantization_level"), "family": details.get("family")},
        )
        _apply_probes(entry, probes)
        out.append(entry)
    return out


def _version(cmd: list[str]) -> str | None:
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=5, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (proc.stdout or proc.stderr).decode(errors="replace").strip().splitlines()
    return text[0][:80] if text else None


def _processor_entries(settings: Settings, probes: dict[str, Any]) -> list[ModelEntry]:
    out = []
    whisper = shutil.which(settings.whisper_cli)
    model = settings.whisper_model
    w = ModelEntry(model=f"whisper.cpp:{model.stem.removeprefix('ggml-')}", provider="whisper.cpp",
                   kind="processor", capabilities={"audio_transcription": "declared"},
                   available=bool(whisper) and model.is_file(),
                   resources={"model_file_bytes": model.stat().st_size if model.is_file() else None,
                              "binary": "whisper-cli" if whisper else None})
    if not w.available:
        w.notes.append("whisper-cli or its model file is missing on this worker")
    _apply_probes(w, probes)
    out.append(w)

    tess = shutil.which(settings.tesseract_cmd)
    t = ModelEntry(model="tesseract", provider="tesseract", kind="processor",
                   capabilities={"ocr": "declared"}, available=bool(tess),
                   resources={"version": _version([tess, "--version"]) if tess else None})
    _apply_probes(t, probes)
    out.append(t)

    try:
        import pypdfium2

        pdf_version = getattr(pypdfium2, "__version__", None) or str(getattr(pypdfium2, "PYPDFIUM_INFO", ""))
        pdf_ok = True
    except ImportError:
        pdf_version, pdf_ok = None, False
    p = ModelEntry(model="pdfium", provider="pdfium", kind="processor",
                   capabilities={"text_extraction": "declared", "document_processing": "declared"},
                   available=pdf_ok, resources={"version": pdf_version})
    _apply_probes(p, probes)
    out.append(p)
    return out


def _mock_entries(settings: Settings) -> list[ModelEntry]:
    caps = {c: "simulated" for c in ("text_generation", "structured_output", "tool_calling",
                                     "image_understanding", "streaming")}
    names = {settings.cheap_model_name or "mock-cheap", settings.strong_model_name or "mock-strong",
             *settings.vision_models}
    return [ModelEntry(model=n, provider="mock", capabilities=dict(caps), available=True,
                       notes=["deterministic mock provider: answers without reading content"])
            for n in sorted(names)]


def build_registry(settings: Settings | None = None) -> list[ModelEntry]:
    settings = settings or get_settings()
    probes = load_probes()
    entries: list[ModelEntry] = []
    provider = (settings.model_provider or "auto").lower()
    if provider == "ollama":
        entries.extend(_ollama_entries(settings, probes))
    elif provider in ("mock", "auto") and not settings.openai_api_key:
        entries.extend(_mock_entries(settings))
    entries.extend(_processor_entries(settings, probes))
    roles = {
        settings.cheap_model_name: "light", settings.strong_model_name: "strong",
        settings.default_eval_model_name: "eval", settings.embedding_model_name: "embedding",
        **{v: "vision" for v in settings.vision_models},
    }
    for e in entries:
        base = e.model.removesuffix(":latest")
        for name, role in roles.items():
            if name and name.removesuffix(":latest") == base:
                e.roles.append(role)
        e.input_modalities, e.output_modalities = _modalities(e.capabilities)
    return entries


# --- cache ----------------------------------------------------------------------

_cache_lock = threading.Lock()
_cache: tuple[float, list[ModelEntry]] | None = None


def registry(max_age_s: float | None = None) -> list[ModelEntry]:
    """The worker's registry, refreshed at most every ``capability_refresh_seconds``."""
    global _cache
    age = get_settings().capability_refresh_seconds if max_age_s is None else max_age_s
    with _cache_lock:
        if _cache is not None and time.monotonic() - _cache[0] < age:
            return _cache[1]
    entries = build_registry()
    with _cache_lock:
        _cache = (time.monotonic(), entries)
    return entries


def lookup(model: str) -> ModelEntry | None:
    base = model.removesuffix(":latest")
    return next((e for e in registry() if e.model.removesuffix(":latest") == base), None)


def set_registry_for_tests(entries: list[ModelEntry] | None) -> None:
    global _cache
    with _cache_lock:
        _cache = None if entries is None else (float("inf"), entries)


def publish(redis_client: Any, worker_id: str) -> None:
    """Advertise this worker's capabilities (TTL key) for the API."""
    settings = get_settings()
    try:
        payload = json.dumps({"worker_id": worker_id, "published_at": time.time(),
                              "models": [e.as_dict() for e in registry()]})
        redis_client.set(f"{REGISTRY_PREFIX}{worker_id}", payload,
                         ex=int(max(30, settings.capability_refresh_seconds * 3)))
    except Exception:  # noqa: BLE001 - informational
        logger.debug("capability publish failed", exc_info=True)

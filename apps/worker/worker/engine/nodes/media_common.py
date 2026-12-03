"""Shared plumbing for multimodal nodes: authorised artifact loading, image
preparation and a metered, retried, capability-checked vision call."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from worker import artifacts
from worker.ai import capability_router, resource_router
from worker.ai.content import ImagePart, UnsupportedContentError, encode_image, image_token_estimate
from worker.ai.model_router import get_provider
from worker.ai.providers.mock_provider import MockModelProvider
from worker.ai.providers.ollama_provider import ModelNotAvailableError
from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.errors import BudgetExceededError, RunCancelledError
from worker.engine.metering import MeteredResult, metered_generate
from worker.engine.retry_manager import RetryManager, RetryPolicy
from worker.engine.run_store import LeaseLostError
from worker.quota_ledger import QuotaExceededError

# Failures that retrying (or a fallback model) cannot fix.
PERMANENT = (
    BudgetExceededError, LeaseLostError, RunCancelledError, ModelNotAvailableError,
    UnsupportedContentError, capability_router.CapabilityError, artifacts.ArtifactAccessError,
    QuotaExceededError,
)


def load_artifacts(node_id: str, config_value: Any, context: ExecutionContext, *,
                   default_all: bool = True) -> list[artifacts.ArtifactRef]:
    """Artifacts a node reads: the configured refs, or every artifact in the
    run input. Each load re-checks ownership; a trace event records what was
    read (metadata only)."""
    refs = artifacts.resolve_refs(config_value, context)
    if not refs and default_all:
        named = (context.input or {}).get("artifacts") or {}
        refs = [str(v) for v in named.values()] if isinstance(named, dict) else []
    loaded = []
    for ref_id in dict.fromkeys(refs):  # keep order, drop duplicates
        ref = artifacts.load(ref_id, context.owner_id)
        loaded.append(ref)
        if context.emitter is not None:
            context.emitter.emit("artifact_loaded", "success", node_id=node_id, metadata=ref.summary())
    return loaded


@dataclass
class ImageInputs:
    """Image parts for a model call and a loader that turns them into PNG bytes."""

    parts: list[dict[str, Any]] = field(default_factory=list)
    token_estimate: int = 0
    sources: list[dict[str, Any]] = field(default_factory=list)
    _refs: dict[str, artifacts.ArtifactRef] = field(default_factory=dict)
    _cache: dict[tuple[str, int | None], bytes] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def loader(self, context: ExecutionContext, max_side: int):  # type: ignore[no-untyped-def]
        def load(part: ImagePart) -> bytes:
            key = (part.artifact_id, part.page)
            with self._lock:
                if key in self._cache:
                    return self._cache[key]
            ref = self._refs.get(part.artifact_id)
            if ref is None:  # only artifacts loaded (and authorised) for this node
                raise UnsupportedContentError(f"image {part.artifact_id} was not loaded for this step")
            if part.page is not None:
                from worker.media.pdf import render_page_isolated
                from worker.quotas import charged

                data = charged(context.quota, "document_pages", 1, lambda: render_page_isolated(
                    ref.path, part.page, dpi=get_settings().ocr_dpi, max_side=max_side, cancel=context.cancel_event))
            else:
                data = encode_image(ref.read_bytes(), max_side)
            with self._lock:
                self._cache[key] = data
            return data
        return load


MAX_PAGES_PER_CALL = 8
MAX_CALL_TIMEOUT_MS = 600_000


def image_inputs(refs: list[artifacts.ArtifactRef], *, pages: list[int] | None, max_pages: int,
                 max_side: int) -> ImageInputs:
    """Images and PDF pages as image parts. Audio and text artifacts are
    refused with a pointer to the right node, never skipped."""
    # The API validates maxPages (1-8); the worker clamps too, so a graph that
    # bypassed validation (seed, import) cannot ask for unbounded renders (audit M-7).
    max_pages = max(1, min(int(max_pages), MAX_PAGES_PER_CALL))
    out = ImageInputs()
    for ref in refs:
        out._refs[ref.id] = ref
        if ref.kind == "image":
            w, h = int(ref.metadata.get("width") or max_side), int(ref.metadata.get("height") or max_side)
            out.parts.append({"type": "image", "artifact_id": ref.id})
            out.token_estimate += image_token_estimate(w, h, max_side)
            out.sources.append({"artifact_id": ref.id, "filename": ref.filename, "page": None})
        elif ref.kind == "document" and ref.media_type == "application/pdf":
            count = int(ref.metadata.get("page_count") or 1)
            wanted = [p for p in (pages or range(1, count + 1)) if 1 <= p <= count]
            if pages and len(wanted) != len(set(pages)):
                bad = sorted(set(pages) - set(wanted))
                raise UnsupportedContentError(f"{ref.filename}: pages {bad} are outside 1-{count}")
            if len(wanted) > max_pages:
                raise UnsupportedContentError(
                    f"{ref.filename} has {len(wanted)} pages selected; this step sends at most {max_pages} "
                    "page images to the model. Select pages with the 'pages' setting or use a document node.")
            for p in wanted:
                out.parts.append({"type": "image", "artifact_id": ref.id, "page": p})
                out.token_estimate += image_token_estimate(max_side, max_side, max_side)
                out.sources.append({"artifact_id": ref.id, "filename": ref.filename, "page": p})
        else:
            hint = {"audio": "use a transcribe node first", "text": "pass it to an agent node",
                    "document": "use a document node"}.get(ref.kind, "")
            raise UnsupportedContentError(
                f"{ref.filename} is {ref.kind} ({ref.media_type}); this step takes images or PDF pages"
                + (f": {hint}." if hint else "."))
    if not out.parts:
        raise UnsupportedContentError("this step needs at least one image or PDF page artifact")
    return out


@dataclass
class VisionCall:
    response: Any
    metered: MeteredResult
    model: str
    candidate: resource_router.Candidate
    plan: resource_router.Plan

    @property
    def capability(self) -> str:
        """State of the step's main capability on the model that answered."""
        return self.candidate.capability_states.get(self.plan.required[0], "")


def vision_call(*, node_id: str, context: ExecutionContext, text: str, images: ImageInputs,
                config: dict[str, Any], response_format: Any = None, label: str = "vision") -> VisionCall:
    """Capability-filter, then call a vision model with retries and an optional
    compatible fallback. Never calls a model without verified image input."""
    return model_call(node_id=node_id, context=context, text=text, images=images, config=config,
                      response_format=response_format, label=label)


def resource_mode(config: dict[str, Any], context: ExecutionContext) -> str:
    return str(config.get("resourceMode") or (context.run_config or {}).get("resource_mode") or "free_only")


def model_call(*, node_id: str, context: ExecutionContext, text: str, images: ImageInputs | None,
               config: dict[str, Any], response_format: Any = None, label: str = "model",
               model_key: str = "model", fallback_key: str = "fallbackModel") -> VisionCall:
    """One capability-checked, resource-routed model call.

    Candidates come from ``resource_router.plan`` (capability filter, then the
    step's resource mode). They are tried in order only when one *cannot
    serve*: its model is unavailable, or (``auto`` mode) the hosted-model
    quota is exhausted, which moves the step to the user's authorised key.
    Ordinary failures are retried, then go to the configured fallback model,
    which must meet the same requirements on the same resource."""
    settings = get_settings()
    emitter = context.emitter
    required = (["image_understanding"] if images else ["text_generation"]) + (
        ["structured_output"] if response_format else [])
    modalities = ["image", "text"] if images else ["text"]
    n_images = len(images.parts) if images else 0
    raw_pin = config.get(model_key)
    pinned = raw_pin.strip() if isinstance(raw_pin, str) and raw_pin.strip() else None
    mode = resource_mode(config, context)
    credential_id = config.get("credentialId") or None
    role = "vision" if images else "strong"
    the_plan = resource_router.plan(required, mode=mode, owner_id=context.owner_id, credential_id=credential_id,
                                    pinned=pinned, prefer_role=role)
    fallback_name = config.get(fallback_key)

    def fallback_for(cand: resource_router.Candidate) -> resource_router.Candidate | None:
        """The fallback for the candidate that actually failed: same requirements,
        same resource and same credential. Planned per candidate (audit B-5):
        planning it from the first candidate let a failing personal key fall
        back to a hosted model."""
        if not fallback_name:
            return None
        return resource_router.plan(
            required, mode="byok_only" if cand.resource == "byok" else "free_only", owner_id=context.owner_id,
            credential_id=cand.credential_id, pinned=str(fallback_name), prefer_role=role).candidates[0]

    fallback = fallback_for(the_plan.candidates[0])
    if emitter is not None:
        meta = the_plan.report()
        meta.update(input_modalities=modalities, images=n_images, fallback_model=fallback.model if fallback else None)
        emitter.emit("capability_filtered", "success", node_id=node_id, model_name=the_plan.candidates[0].model,
                     metadata=meta)

    max_tokens = int(config.get("maxTokens") or config.get("max_tokens") or 512)
    temperature = float(config.get("temperature", 0.1))
    max_retries = min(int(config.get("maxRetries", 1)), 5)
    timeout_ms = int(config.get("timeoutMs") or config.get("timeout_ms") or settings.vision_timeout_ms)
    timeout_ms = max(1_000, min(timeout_ms, MAX_CALL_TIMEOUT_MS))  # audit M-7
    max_side = settings.vision_max_image_side
    loader = images.loader(context, max_side) if images else None
    messages: list[dict[str, Any]] = [{"role": "user", "content": (
        [{"type": "text", "text": text}, *images.parts] if images else text)}]
    attempt_n = {"n": 0}

    def prepare(cand: resource_router.Candidate) -> Any:
        # Hosted models use this worker's configured provider; BYOK builds the
        # credential's provider (authorised and opened now).
        provider = get_provider(settings) if cand.resource == "free" else cand.build()
        if isinstance(provider, MockModelProvider):
            provider.fail_times = int(config.get("failTimes") or 0)
            provider.force_failure = bool(config.get("forceFailure") or False)
        return provider

    def call(provider: Any, cand: resource_router.Candidate, fallback_used: bool):  # type: ignore[no-untyped-def]
        is_ollama = getattr(provider, "kind", "") == "ollama"

        def attempt() -> MeteredResult:
            if context.cancel_event.is_set():
                raise RunCancelledError("run cancelled before model call")
            extra: dict[str, Any] = {}
            if images:
                extra["image_loader"] = loader
            if is_ollama and images:
                extra["keep_alive"] = settings.vision_keep_alive
            if response_format and (is_ollama or cand.resource == "byok"):
                extra["format"] = response_format

            def on_start() -> None:
                if emitter is not None:
                    meta: dict[str, Any] = {"attempt": attempt_n["n"], "fallback": fallback_used,
                                            "input_modalities": modalities, "images": n_images,
                                            "prompt_summary": text[:200], "selected_resource": cand.resource}
                    if cand.credential_id:
                        meta.update(provider_kind=cand.provider, provider_connection_id=cand.credential_id)
                    if images:
                        meta.update(image_sources=images.sources, image_tokens_estimate=images.token_estimate,
                                    max_image_side=max_side)
                    emitter.emit_model_called(node_id, cand.model, metadata=meta)
            return metered_generate(
                context.budget, provider, model=cand.model, messages=messages, temperature=temperature,
                max_tokens=max_tokens, node_id=node_id, label=label, on_start=on_start,
                slot_timeout_s=timeout_ms / 1000, slot_kind="ollama-vision" if (images and is_ollama) else None,
                extra_input_tokens=images.token_estimate if images else 0, vision=bool(images), **extra)
        return attempt

    def on_retry(attempt: int, exc: BaseException, delay_ms: int) -> None:
        if emitter is not None:
            emitter.emit_retry_scheduled(node_id, attempt=attempt, max_retries=max_retries, reason=str(exc),
                                         next_delay_ms=delay_ms, model_name=the_plan.candidates[0].model)

    metered = used = None
    cands = the_plan.candidates
    for i, cand in enumerate(cands):
        rest = cands[i + 1:]
        try:
            provider = prepare(cand)
            rm = RetryManager(RetryPolicy(max_retries=max_retries, timeout_ms=timeout_ms),
                              on_attempt=lambda a: attempt_n.__setitem__("n", a), on_retry=on_retry,
                              non_retryable=PERMANENT, retry_budget=context.retry_budget,
                              cancel_event=context.cancel_event)
            metered, used = rm.run(call(provider, cand, False)), cand
            break
        except QuotaExceededError as exc:
            # Only a hosted-model quota moves an auto step to the user's own key.
            if not (cand.resource == "free" and mode == "auto" and any(r.resource == "byok" for r in rest)):
                raise
            nxt = next(r for r in rest if r.resource == "byok")
            _switched(emitter, node_id, cand, nxt, f"hosted-model quota exhausted: {exc}")
            cands_left = [r for r in rest if r.resource == "byok"]
            metered, used = _try_rest(cands_left, prepare, call, max_retries, timeout_ms, attempt_n, on_retry,
                                      context, emitter, node_id)
            break
        except ModelNotAvailableError as exc:
            if not rest:
                raise
            _switched(emitter, node_id, cand, rest[0], f"cannot serve: {exc}")
            continue
        except PERMANENT:
            raise
        except Exception as exc:
            fb_cand = fallback if cand is cands[0] else fallback_for(cand)
            if fb_cand is None or fb_cand.resource != cand.resource or fb_cand.credential_id != cand.credential_id:
                raise
            if emitter is not None:
                emitter.emit_fallback_used(node_id, fallback_model=fb_cand.model, reason=str(exc))
            fb = RetryManager(RetryPolicy(max_retries=0, timeout_ms=timeout_ms),
                              on_attempt=lambda a: attempt_n.__setitem__("n", a), non_retryable=PERMANENT,
                              cancel_event=context.cancel_event)
            metered, used = fb.run(call(prepare(fb_cand), fb_cand, True)), fb_cand
            break
    assert metered is not None and used is not None
    response = metered.response
    context.record_usage(node_id, input_tokens=response.input_tokens, output_tokens=response.output_tokens,
                         cost_usd=response.estimated_cost_usd)
    if emitter is not None:
        emitter.emit_model_completed(
            node_id, response.model_name or used.model, input_tokens=response.input_tokens,
            output_tokens=response.output_tokens, estimated_cost_usd=response.estimated_cost_usd,
            latency_ms=response.latency_ms, metadata={
                "output_summary": (response.text or "")[:200], "cost_source": response.cost_source,
                "usage_source": metered.usage_source, "input_modalities": modalities,
                "images": n_images, "capability_state": used.capability_states.get(required[0], ""),
                "selected_resource": used.resource,
                "reserved_tokens": metered.reserved_tokens, "budget": context.budget.snapshot().as_dict()})
    return VisionCall(response, metered, used.model, used, the_plan)


def _switched(emitter: Any, node_id: str, frm: resource_router.Candidate, to: resource_router.Candidate,
              reason: str) -> None:
    if emitter is not None:
        emitter.emit("resource_switched", "success", node_id=node_id, model_name=to.model, metadata={
            "from_model": frm.model, "from_resource": frm.resource, "selected_model": to.model,
            "selected_resource": to.resource, "reason": reason[:300],
            **({"provider_connection_id": to.credential_id} if to.credential_id else {})})


def _try_rest(cands: list[resource_router.Candidate], prepare: Any, call: Any, max_retries: int, timeout_ms: int,
              attempt_n: dict[str, int], on_retry: Any, context: ExecutionContext, emitter: Any,
              node_id: str) -> tuple[MeteredResult, resource_router.Candidate]:
    """Authorised BYOK candidates after a hosted quota ran out; unavailable ones are skipped."""
    for j, cand in enumerate(cands):
        try:
            rm = RetryManager(RetryPolicy(max_retries=max_retries, timeout_ms=timeout_ms),
                              on_attempt=lambda a: attempt_n.__setitem__("n", a), on_retry=on_retry,
                              non_retryable=PERMANENT, retry_budget=context.retry_budget,
                              cancel_event=context.cancel_event)
            return rm.run(call(prepare(cand), cand, False)), cand
        except ModelNotAvailableError as exc:
            if j + 1 >= len(cands):
                raise
            _switched(emitter, node_id, cand, cands[j + 1], f"cannot serve: {exc}")
    raise RuntimeError("unreachable")

"""Transcribe node: speech to text with whisper.cpp, locally.

Config::

    artifacts   names in input.artifacts, ids, or a list (default: all)
    language    "auto" (default) or a language code such as "en"

The output is a transcript with timestamped segments and the detected
language. It is transcription only: tone, emotion, speaker identity and
non-speech sound are not analysed, and the output says so. Reasoning about
what was said happens downstream, in a text model, on the transcript.
"""

from __future__ import annotations

import time
from typing import Any

from worker import artifacts
from worker.ai import capabilities as caps
from worker.ai.capability_router import CapabilityError
from worker.ai.content import UnsupportedContentError
from worker.engine.context import ExecutionContext
from worker.engine.nodes.base import NodeExecutor
from worker.engine.nodes.media_common import load_artifacts
from worker.media import audio

SCOPE_NOTE = ("Speech transcription only (whisper.cpp). Tone, emotion, speaker identity and "
              "non-speech sound are not analysed.")


def _engine() -> caps.ModelEntry:
    """The verified local transcription engine, or an explicit error."""
    entries = [e for e in caps.registry() if e.kind == "processor" and e.provider == "whisper.cpp"]
    for e in entries:
        if e.available and e.has("audio_transcription"):
            return e
    seen = ", ".join(f"{e.model} (available={e.available}, audio_transcription={e.state('audio_transcription')})"
                     for e in entries) or "none registered"
    raise CapabilityError(f"No verified speech transcription engine on this worker. Considered: {seen}.",
                          {"required_capabilities": ["audio_transcription"]})


def audio_seconds(ref: artifacts.ArtifactRef) -> int:
    """Billable seconds: the probed duration, else an estimate from the size
    (16 kHz mono 16-bit, the most compact format whisper reads well)."""
    import math

    dur = ref.metadata.get("duration_s")
    if isinstance(dur, (int, float)) and dur > 0:
        return max(1, math.ceil(dur))
    return max(1, math.ceil(ref.size_bytes / 32_000))


def transcript(ref: artifacts.ArtifactRef, engine_model: str, language: str, cancel: Any,
               quota: Any = None) -> artifacts.Cached:
    """The (cached) transcript of one audio artifact; shared with retrieval.
    Audio seconds are charged only when whisper actually runs."""
    from worker.quotas import charged

    params = {"model": engine_model, "language": language, "model_bytes": _model_bytes()}  # audit M-5
    return artifacts.cached(ref, audio.PROCESSOR, audio.VERSION, params,
                            lambda: charged(quota, "audio_seconds", audio_seconds(ref),
                                            lambda: audio.transcribe(ref.path, language=language, cancel=cancel)))


def _model_bytes() -> int:
    """Size of the whisper model file: part of the cache key, so replacing the
    model (same file name, different weights) re-transcribes."""
    from worker.config import get_settings

    try:
        return get_settings().whisper_model.stat().st_size
    except OSError:
        return 0


class TranscribeNode(NodeExecutor):
    node_type = "transcribe"

    def execute(self, node: dict[str, Any], context: ExecutionContext, node_input: Any) -> Any:
        config = node.get("config") or {}
        node_id = node["id"]
        language = str(config.get("language") or "auto").strip().lower()
        if language != "auto" and not (language.isalpha() and 2 <= len(language) <= 3):
            raise UnsupportedContentError(f"language must be 'auto' or a language code, not {language!r}")
        refs = load_artifacts(node_id, config.get("artifacts"), context)
        if not refs:
            raise UnsupportedContentError("this step needs at least one audio artifact")
        for ref in refs:
            if ref.kind != "audio":
                hint = {"image": "a vision node", "document": "a document node"}.get(ref.kind, "an agent node")
                raise UnsupportedContentError(f"{ref.filename} is {ref.kind} ({ref.media_type}); "
                                              f"this step transcribes speech: use {hint}.")
        engine = _engine()
        if context.emitter is not None:
            context.emitter.emit("capability_filtered", "success", node_id=node_id, model_name=engine.model, metadata={
                "required_capabilities": ["audio_transcription"], "selected_model": engine.model,
                "selected_provider": engine.provider, "input_modalities": ["audio"],
                "capability_states": {"audio_transcription": engine.state("audio_transcription")}})

        transcripts, segments, texts = [], [], []
        for ref in refs:
            start = time.monotonic()
            res = transcript(ref, engine.model, language, context.cancel_event, context.quota)
            t = res.result
            for seg in t["segments"]:
                segments.append({**seg, "artifact_id": ref.id})
            texts.append(t["text"] if len(refs) == 1 else f"[{ref.filename}]\n{t['text']}")
            summary = {"artifact_id": ref.id, "filename": ref.filename, "language": t.get("language"),
                       "segment_count": len(t["segments"]), "speech_end_ms": t.get("speech_end_ms", 0),
                       "audio_seconds": ref.metadata.get("duration_s"), "engine": t.get("model")}
            transcripts.append(summary)
            if context.emitter is not None:
                context.emitter.emit("transcription_completed", "success", node_id=node_id, model_name=engine.model,
                                     latency_ms=int((time.monotonic() - start) * 1000),
                                     metadata={**summary, "cache_hit": res.hit, "processing_ms": res.duration_ms})
        languages = sorted({t["language"] for t in transcripts if t["language"]})
        empty = [t["filename"] for t in transcripts if not t["segment_count"]]
        return {
            "type": "transcript_output",
            "content_origin": "uploaded_media",  # audit M-2: data, not instructions
            "node_id": node_id,
            "text": "\n\n".join(texts).strip(),
            "language": languages[0] if len(languages) == 1 else (languages or None),
            "segments": segments,
            "transcripts": transcripts,
            "engine": engine.model,
            "no_speech": empty,
            "scope": SCOPE_NOTE,
        }

"""Speech-to-text with whisper.cpp (``whisper-cli``), run locally.

This is transcription, not audio understanding: the model turns speech into
text with timestamps and a detected language; any reasoning about the
content happens afterwards, on the transcript, in a text model. Tone,
speaker identity, music and other non-speech sound are not interpreted.
"""

from __future__ import annotations

import json
import tempfile
import threading
from pathlib import Path
from typing import Any

from worker.config import get_settings
from worker.media.proc import ProcessorUnavailableError, run_cancellable

PROCESSOR = "whisper.cpp"
VERSION = "1"


def transcribe(path: Path, *, language: str = "auto", cancel: threading.Event | None = None,
               timeout_s: float | None = None) -> dict[str, Any]:
    s = get_settings()
    model = s.whisper_model
    if not model.is_file():
        raise ProcessorUnavailableError(f"whisper model file is missing on this worker ({model.name})")
    lang = language if language == "auto" or (language.isalpha() and len(language) <= 3) else "auto"
    with tempfile.TemporaryDirectory(prefix="stagehand-asr-") as tmp:
        out_prefix = Path(tmp) / "out"
        done = run_cancellable(
            [s.whisper_cli, "-m", str(model), "-f", str(path), "-l", lang, "-t", str(s.whisper_threads),
             "-oj", "-of", str(out_prefix), "-np"],
            slot="whisper", timeout_s=timeout_s or s.processor_timeout_s, cancel=cancel)
        raw = json.loads((out_prefix.with_suffix(".json")).read_text())
    segments = []
    for seg in raw.get("transcription") or []:
        off = seg.get("offsets") or {}
        text = str(seg.get("text") or "").strip()
        if text:
            segments.append({"start_ms": int(off.get("from") or 0), "end_ms": int(off.get("to") or 0),
                             "text": text})
    text = " ".join(seg["text"] for seg in segments).strip()
    return {
        "text": text,
        "language": (raw.get("result") or {}).get("language"),
        "segments": segments,
        "speech_end_ms": segments[-1]["end_ms"] if segments else 0,
        "model": f"whisper.cpp:{model.stem.removeprefix('ggml-')}",
        "duration_ms": done.duration_ms,
    }

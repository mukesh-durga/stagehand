"""OCR with Tesseract (a local program, run without a shell)."""

from __future__ import annotations

import threading
from typing import Any

from worker.config import get_settings
from worker.media.proc import run_cancellable

PROCESSOR = "tesseract-ocr"
VERSION = "1"


def ocr_png(png: bytes, *, cancel: threading.Event | None = None, lang: str = "eng",
            timeout_s: float | None = None) -> dict[str, Any]:
    """Text and mean word confidence (0-100) of one image."""
    s = get_settings()
    done = run_cancellable([s.tesseract_cmd, "stdin", "stdout", "-l", lang, "--psm", "3", "tsv"],
                           slot="ocr", timeout_s=timeout_s or s.processor_timeout_s,
                           cancel=cancel, stdin=png)
    lines: dict[tuple[int, int, int], list[str]] = {}
    confs: list[float] = []
    rows = done.stdout.decode(errors="replace").splitlines()
    for row in rows[1:]:
        cols = row.split("\t")
        if len(cols) < 12 or cols[0] != "5":  # level 5 = word
            continue
        word = cols[11].strip()
        if not word:
            continue
        key = (int(cols[2]), int(cols[3]), int(cols[4]))  # block, paragraph, line
        lines.setdefault(key, []).append(word)
        try:
            confs.append(float(cols[10]))
        except ValueError:
            pass
    text = "\n".join(" ".join(words) for _, words in sorted(lines.items()))
    return {"text": text, "chars": len(text), "words": len(confs),
            "mean_confidence": round(sum(confs) / len(confs), 1) if confs else None,
            "duration_ms": done.duration_ms}

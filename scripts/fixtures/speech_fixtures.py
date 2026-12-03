#!/usr/bin/env python3
"""Generate the speech fixtures with a redistributable local voice.

Every committed speech file in the repository comes from this script. It
replaces the earlier macOS ``say`` clips, whose redistribution terms were
never confirmed (those were never published).

Engine and voice (see ``docs/release/speech-fixtures.md`` for the licences):

- Piper TTS ``piper-tts==1.8.0`` (GPL-3.0-or-later program; its licence does
  not cover the audio it outputs).
- Voice ``en_US-ljspeech-medium`` from ``rhasspy/piper-voices`` (MIT),
  trained from scratch on the public-domain LJ Speech dataset.

Run it in its own virtual environment; Piper is not a worker dependency::

    uv venv /tmp/piper && uv pip install --python /tmp/piper/bin/python piper-tts==1.8.0
    curl -LO https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx
    curl -LO https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx.json
    ln -s /tmp/piper/lib/python3.12/site-packages/piper/espeak-ng-data /tmp/esd   # short path, see --espeak-data
    /tmp/piper/bin/python scripts/fixtures/speech_fixtures.py --voice en_US-ljspeech-medium.onnx --espeak-data /tmp/esd

The script checks the voice file's SHA-256, writes 16 kHz mono 16-bit WAV
files, and records what it did in ``scripts/fixtures/speech_fixtures.json``.
Synthesis is not bit-for-bit repeatable (the voice samples noise), so the
committed files and the hashes in the manifest are the reference copies.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import io
import json
import platform
import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path(__file__).with_suffix(".json")
VOICE_ID = "en_US-ljspeech-medium"
VOICE_SHA256 = "6f52a751e2349abe7a76735eb09dc1875298c77ea2342ffd2fef79ff81b87f22"
VOICE_URL = "https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_US/ljspeech/medium"
RATE = 16_000
GAP_S = 0.25  # silence between sentences and at both ends

# (outputs, length_scale, text). Text is exactly what is spoken; numbers are
# written as words where a listener would hear digits ("five zero two one").
# length_scale > 1 speaks more slowly, standing in for the old speaking rates.
CLIPS: list[tuple[list[str], float, str]] = [
    (["apps/worker/evals/multimodal/data/asr_0.wav", "apps/worker/worker/ai/data/probe_speech.wav"], 1.00,
     "Please reset the password for my billing account before Friday."),
    (["apps/worker/evals/multimodal/data/asr_1.wav"], 1.03,
     "Our invoice export has failed twice since Monday with error code five zero two one."),
    (["apps/worker/evals/multimodal/data/asr_2.wav"], 0.97,
     "The delivery to the Rotterdam warehouse arrived two pallets short."),
    (["apps/worker/evals/multimodal/data/asr_3.wav"], 1.06,
     "I would like to cancel the annual plan and get a refund for the unused months."),
    (["apps/worker/evals/multimodal/data/asr_4.wav"], 1.00,
     "The dashboard shows checkout latency above three seconds in the European region."),
    (["apps/worker/demos/media/call_urgent.wav"], 1.00,
     "Hi, this is Dana from Northwind Trading. Checkout has been failing for all our customers since nine "
     "this morning and we are losing orders right now. Please escalate this immediately."),
    (["apps/worker/demos/media/call_routine.wav"], 1.05,
     "Hello, I would like to know whether my invoice for March can be sent to a different email address. "
     "There is no rush, next week is fine."),
    (["apps/worker/tests/data/support_call.wav"], 1.00,
     "Hi, this is Dana from accounting. Our invoice export has failed twice since Monday with error code "
     "five zero two one. Please escalate it before the quarter closes on Friday."),
]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resample(x: np.ndarray, rate_in: int, rate_out: int) -> np.ndarray:
    """Band-limited resampling by truncating the spectrum (clips are short)."""
    if rate_in == rate_out:
        return x
    n_out = round(len(x) * rate_out / rate_in)
    spec = np.fft.rfft(x)[: n_out // 2 + 1]
    return np.fft.irfft(spec, n_out) * (n_out / len(x))


def synthesize(voice, text: str, length_scale: float) -> np.ndarray:  # type: ignore[no-untyped-def]
    from piper import SynthesisConfig

    cfg = SynthesisConfig(length_scale=length_scale)
    gap = np.zeros(int(GAP_S * RATE), dtype=np.float32)
    parts = [gap]
    for chunk in voice.synthesize(text, syn_config=cfg):
        parts += [resample(chunk.audio_float_array.astype(np.float64), chunk.sample_rate, RATE), gap]
    return np.concatenate(parts)


def to_wav(x: np.ndarray) -> bytes:
    pcm = (np.clip(x, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--voice", required=True, help=f"path to {VOICE_ID}.onnx (its .json must sit beside it)")
    ap.add_argument("--espeak-data", help="espeak-ng-data directory; espeak-ng rejects long paths, so on macOS "
                    "point this at a short symlink to piper/espeak-ng-data inside the virtual environment")
    args = ap.parse_args(argv)
    from piper import PiperVoice

    model = Path(args.voice)
    if _sha256(model.read_bytes()) != VOICE_SHA256:
        raise SystemExit(f"{model} is not the pinned {VOICE_ID} voice (SHA-256 mismatch)")
    voice = PiperVoice.load(str(model), **({"espeak_data_dir": args.espeak_data} if args.espeak_data else {}))
    clips = []
    for outputs, scale, text in CLIPS:
        data = to_wav(synthesize(voice, text, scale))
        for rel in outputs:
            (ROOT / rel).parent.mkdir(parents=True, exist_ok=True)
            (ROOT / rel).write_bytes(data)
        frames = (len(data) - 44) // 2
        clips.append({"files": outputs, "text": text, "length_scale": scale,
                      "duration_s": round(frames / RATE, 2), "bytes": len(data), "sha256": _sha256(data)})
        print(f"{outputs[0]}: {frames / RATE:.2f} s")
    MANIFEST.write_text(json.dumps({
        "generator": "python scripts/fixtures/speech_fixtures.py",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "engine": {"name": "piper-tts", "version": importlib.metadata.version("piper-tts"),
                   "licence": "GPL-3.0-or-later (program only)", "onnxruntime": importlib.metadata.version("onnxruntime")},
        "voice": {"id": VOICE_ID, "sha256": VOICE_SHA256, "source": VOICE_URL, "licence": "MIT (rhasspy/piper-voices)",
                  "training_data": "LJ Speech 1.1, public domain (https://keithito.com/LJ-Speech-Dataset/)",
                  "training": "trained from scratch (model card)"},
        "format": {"sample_rate": RATE, "channels": 1, "sample_width_bits": 16},
        "host": {"machine": platform.machine(), "system": platform.system()},
        "clips": clips,
    }, indent=2) + "\n")
    print(f"wrote {MANIFEST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

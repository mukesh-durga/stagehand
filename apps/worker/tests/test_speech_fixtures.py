"""Every committed speech clip is the one recorded in the fixture manifest.

The manifest (``scripts/fixtures/speech_fixtures.json``) records how each clip
was made and under which licences. A clip replaced without regenerating the
manifest fails here, so audio of unknown origin cannot slip in unnoticed.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import wave
from pathlib import Path

import pytest

from worker.ai import probe

ROOT = Path(__file__).resolve().parents[3]
MANIFEST = json.loads((ROOT / "scripts" / "fixtures" / "speech_fixtures.json").read_text())
FILES = [(rel, clip) for clip in MANIFEST["clips"] for rel in clip["files"]]


def test_manifest_records_provenance() -> None:
    assert MANIFEST["voice"]["id"] == "en_US-ljspeech-medium"
    assert "public domain" in MANIFEST["voice"]["training_data"]
    assert MANIFEST["voice"]["licence"].startswith("MIT")
    assert MANIFEST["engine"]["name"] == "piper-tts"


@pytest.mark.parametrize(("rel", "clip"), FILES, ids=[rel for rel, _ in FILES])
def test_clip_matches_manifest(rel: str, clip: dict) -> None:
    data = (ROOT / rel).read_bytes()
    assert hashlib.sha256(data).hexdigest() == clip["sha256"]
    with wave.open(str(ROOT / rel)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert abs(w.getnframes() / 16000 - clip["duration_s"]) < 0.01


def test_every_tracked_wav_is_in_the_manifest() -> None:
    try:
        tracked = subprocess.run(["git", "ls-files", "*.wav"], cwd=ROOT, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    assert set(tracked.stdout.split()) == {rel for rel, _ in FILES}


def test_whisper_probe_uses_the_packaged_clip() -> None:
    assert probe.PROBE_SPEECH.is_file()
    assert probe.PROBE_SPEECH.resolve().is_relative_to((ROOT / "apps" / "worker" / "worker").resolve())

"""Validate untrusted uploads and extract their metadata (Phase 40).

The declared file name and Content-Type are hints only. The type is decided
from the file's own signature, then the file is parsed by a library that
understands it, within limits:

* **Images** (PNG, JPEG, WebP): Pillow with a pixel cap
  (``Image.MAX_IMAGE_PIXELS``), so a decompression bomb is rejected before
  it is decoded; ``verify()`` checks structure; the side length is capped.
* **PDF**: parsed by PDFium in a *child process* with a time limit, so a
  malformed or hostile file cannot hang or crash the API. Encrypted files and
  files over the page limit are rejected. JavaScript and embedded files are
  reported, never executed (PDFium's form and script environments are not
  initialised).
* **Audio** (WAV, FLAC, MP3, OGG): header checks; duration from the WAV or
  FLAC header, capped. MP3 and OGG durations are measured when transcribed.
* **Text**: strict UTF-8, no NUL bytes, size cap.

Nothing here executes uploaded content, and nothing logs its bytes.
"""

from __future__ import annotations

import json
import struct
import subprocess
import sys
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class MediaRejected(Exception):
    """The upload is not an allowed, well-formed file of a supported type."""


@dataclass
class Probe:
    kind: str  # image | document | audio | text
    media_type: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Limits:
    max_image_pixels: int = 40_000_000
    max_image_side: int = 10_000
    max_pdf_pages: int = 50
    max_audio_seconds: int = 900
    max_text_bytes: int = 2_000_000
    probe_timeout_s: float = 20.0


# --- signatures ----------------------------------------------------------

def sniff(head: bytes, filename: str) -> str | None:
    """Media type from the file's leading bytes (None: not a supported type)."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if head.startswith(b"fLaC"):
        return "audio/flac"
    if head.startswith(b"OggS"):
        return "audio/ogg"
    if head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    lower = filename.lower()
    if lower.endswith((".txt", ".md", ".csv", ".log")) and b"\x00" not in head:
        return "text/markdown" if lower.endswith(".md") else "text/csv" if lower.endswith(".csv") else "text/plain"
    return None


def probe(path: Path, head: bytes, filename: str, limits: Limits) -> Probe:
    media_type = sniff(head, filename)
    if media_type is None:
        raise MediaRejected(
            "unsupported file type: images (PNG, JPEG, WebP), PDF, plain text "
            "(.txt, .md, .csv) and audio (WAV, FLAC, MP3, OGG) are accepted")
    if media_type.startswith("image/"):
        return Probe("image", media_type, _probe_image(path, media_type, limits))
    if media_type == "application/pdf":
        return Probe("document", media_type, _probe_pdf(path, limits))
    if media_type.startswith("audio/"):
        return Probe("audio", media_type, _probe_audio(path, media_type, limits))
    return Probe("text", media_type, _probe_text(path, limits))


# --- images --------------------------------------------------------------

_PIL_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}


def _probe_image(path: Path, media_type: str, limits: Limits) -> dict[str, Any]:
    from PIL import Image, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = limits.max_image_pixels  # larger raises before decoding
    try:
        with Image.open(path) as img:
            if img.format != _PIL_FORMATS[media_type]:
                raise MediaRejected("image content does not match its signature")
            width, height = img.size
            mode = img.mode
            frames = getattr(img, "n_frames", 1)
            img.verify()
        if width * height > limits.max_image_pixels:
            raise MediaRejected(f"image has {width * height} pixels (limit {limits.max_image_pixels})")
        if max(width, height) > limits.max_image_side:
            raise MediaRejected(f"image side {max(width, height)} px exceeds {limits.max_image_side}")
        if frames != 1:
            raise MediaRejected("animated images are not supported")
        # verify() leaves the file unusable; decode once fully to catch truncation.
        with Image.open(path) as img:
            img.load()
    except MediaRejected:
        raise
    except Image.DecompressionBombError as exc:
        raise MediaRejected(f"image rejected as a decompression bomb: {exc}") from None
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise MediaRejected(f"malformed image ({type(exc).__name__})") from None
    return {"width": width, "height": height, "mode": mode}


# --- PDF (child process) -------------------------------------------------

def _probe_pdf(path: Path, limits: Limits) -> dict[str, Any]:
    result = run_child(["pdf", str(path), str(limits.max_pdf_pages)], limits.probe_timeout_s)
    if "error" in result:
        raise MediaRejected(result["error"])
    return result


# Address-space cap for parser children (Linux; audit Q-9). A hostile PDF or
# image then fails the child with MemoryError instead of exhausting the host.
CHILD_MEMORY_LIMIT_MB = 1536


def _limit_memory() -> None:
    try:
        import resource

        limit = CHILD_MEMORY_LIMIT_MB * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (ImportError, ValueError, OSError):
        pass  # not enforced on macOS; the pixel and page caps still apply


def run_child(args: list[str], timeout_s: float) -> dict[str, Any]:
    """Run this module as a child process (``python -m app.services.media_probe``)."""
    try:
        proc = subprocess.run(  # noqa: S603 - fixed interpreter and module, no shell
            [sys.executable, "-m", "app.services.media_probe", *args],
            capture_output=True, timeout=timeout_s, check=False,
            cwd=str(Path(__file__).resolve().parents[2]),
            preexec_fn=_limit_memory,  # noqa: PLW1509 - no threads are touched in the child
        )
    except subprocess.TimeoutExpired:
        return {"error": f"file took longer than {timeout_s:.0f} s to inspect"}
    if proc.returncode != 0:
        return {"error": "malformed file (the parser failed)"}
    try:
        return json.loads(proc.stdout.decode() or "{}")
    except ValueError:
        return {"error": "malformed file (no parser result)"}


def _child_pdf(path: str, max_pages: int) -> dict[str, Any]:
    import pypdfium2 as pdfium

    raw = Path(path).read_bytes()
    try:
        pdf = pdfium.PdfDocument(raw)
    except pdfium.PdfiumError as exc:
        msg = str(exc).lower()
        if "password" in msg:
            return {"error": "encrypted PDFs are not supported"}
        return {"error": "malformed PDF"}
    try:
        pages = len(pdf)
        if pages == 0:
            return {"error": "the PDF has no pages"}
        if pages > max_pages:
            return {"error": f"the PDF has {pages} pages (limit {max_pages})"}
        meta = {k: str(v)[:200] for k, v in (pdf.get_metadata_dict() or {}).items() if v}
        text_chars = []
        sizes = []
        for i in range(pages):
            page = pdf[i]
            w, h = page.get_size()
            sizes.append([round(w), round(h)])
            textpage = page.get_textpage()
            text_chars.append(len(textpage.get_text_range().strip()))
            textpage.close()
            page.close()
    finally:
        pdf.close()
    return {
        "page_count": pages,
        "page_sizes_pt": sizes[:5],
        "text_chars_per_page": text_chars,
        "has_text_layer": any(c > 20 for c in text_chars),
        "pages_without_text": [i + 1 for i, c in enumerate(text_chars) if c <= 20],
        "contains_javascript": b"/JavaScript" in raw or b"/JS " in raw or b"/JS(" in raw,
        "contains_embedded_files": b"/EmbeddedFile" in raw,
        "info": meta,
    }


def _child_preview(path: str, out: str, kind: str, max_side: int) -> dict[str, Any]:
    from PIL import Image

    if kind == "document":
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(Path(path).read_bytes())
        try:
            page = pdf[0]
            w, h = page.get_size()
            scale = min(2.0, max_side / max(w, h))
            img = page.render(scale=scale).to_pil()
            page.close()
        finally:
            pdf.close()
    else:
        img = Image.open(path)
        img.load()
    img = img.convert("RGB")
    img.thumbnail((max_side, max_side))
    img.save(out, "PNG", optimize=True)
    return {"width": img.width, "height": img.height}


def preview(path: Path, out: Path, kind: str, max_side: int, timeout_s: float) -> dict[str, Any]:
    """Render a preview into ``out`` atomically (audit Q-8): the child writes a
    private temporary file, which replaces ``out`` only after it succeeded, so a
    killed or concurrent render never leaves a truncated cached PNG."""
    import os
    import uuid

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{uuid.uuid4().hex}.part")
    try:
        result = run_child(["preview", str(path), str(tmp), kind, str(max_side)], timeout_s)
        if "error" not in result and tmp.is_file():
            os.replace(tmp, out)
        return result
    finally:
        tmp.unlink(missing_ok=True)


# --- audio ---------------------------------------------------------------

def _probe_audio(path: Path, media_type: str, limits: Limits) -> dict[str, Any]:
    meta: dict[str, Any] = {"container": media_type.split("/")[1]}
    if media_type == "audio/wav":
        try:
            with wave.open(str(path), "rb") as w:
                frames, rate = w.getnframes(), w.getframerate()
                meta.update(channels=w.getnchannels(), sample_rate=rate,
                            sample_width_bits=w.getsampwidth() * 8)
        except (wave.Error, EOFError) as exc:
            raise MediaRejected(f"malformed WAV ({exc})") from None
        if rate <= 0:
            raise MediaRejected("malformed WAV (sample rate 0)")
        meta["duration_s"] = round(frames / rate, 3)
    elif media_type == "audio/flac":
        meta.update(_flac_streaminfo(path))
        if meta.get("duration_s") is None:
            raise MediaRejected("FLAC without a length in its STREAMINFO is not supported; re-encode the file")
    elif media_type == "audio/mpeg":
        meta.update(_mp3_info(path))
    else:  # audio/ogg
        meta.update(_ogg_info(path))
    # Every accepted audio file now has a measured duration, so the length cap
    # and per-second billing apply to MP3 and Ogg too (audit Q-2/Q-7).
    duration = meta.get("duration_s")
    if duration is not None and duration > limits.max_audio_seconds:
        raise MediaRejected(f"audio is {duration:.0f} s long (limit {limits.max_audio_seconds} s)")
    if duration is not None and duration <= 0:
        raise MediaRejected("audio has no samples")
    return meta


_MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
_MP3_BITRATES = {  # kbit/s by (MPEG-1?, layer)
    (True, 3): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 1): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 3): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (False, 1): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}


def _mp3_frame(h: bytes) -> tuple[int, int, int] | None:
    """(frame bytes, samples, sample rate) of an MPEG audio frame header, or None.
    ``layer`` bits: 3 = Layer I, 2 = Layer II, 1 = Layer III."""
    if len(h) < 4 or h[0] != 0xFF or (h[1] & 0xE0) != 0xE0:
        return None
    version, layer = (h[1] >> 3) & 3, (h[1] >> 1) & 3
    br_idx, sr_idx, pad = h[2] >> 4, (h[2] >> 2) & 3, (h[2] >> 1) & 1
    if version == 1 or layer == 0 or br_idx in (0, 15) or sr_idx == 3:
        return None
    mpeg1 = version == 3
    rate = _MP3_RATES[version][sr_idx]
    bitrate = _MP3_BITRATES[(mpeg1, layer)][br_idx] * 1000
    if layer == 3:  # Layer I
        return (12 * bitrate // rate + pad) * 4, 384, rate
    if layer == 1 and not mpeg1:  # Layer III, MPEG-2/2.5
        return 72 * bitrate // rate + pad, 576, rate
    return 144 * bitrate // rate + pad, 1152, rate


def _mp3_info(path: Path) -> dict[str, Any]:
    """Duration by walking every MPEG frame header (works for CBR and VBR).
    A file that is not a run of valid frames is rejected (the 2-byte signature
    check alone accepted anything starting with FF Ex)."""
    data = path.read_bytes()
    i = 0
    if data[:3] == b"ID3" and len(data) >= 10:
        size = (data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F)
        i = 10 + size + (10 if data[5] & 0x10 else 0)
    frames = samples = 0
    rate = 0
    while i + 4 <= len(data):
        frame = _mp3_frame(data[i:i + 4])
        if frame is None or frame[0] <= 4:
            break  # end of the audio (e.g. an ID3v1 "TAG" trailer) or junk
        length, n, rate = frame
        if i + length > len(data) + 1:
            break  # truncated last frame
        frames += 1
        samples += n
        i += length
    if frames < 2 or not rate:
        raise MediaRejected("malformed MP3 (no run of valid MPEG audio frames)")
    return {"sample_rate": rate, "frames": frames, "duration_s": round(samples / rate, 3)}


def _ogg_info(path: Path) -> dict[str, Any]:
    """Duration from the last page's granule position (Vorbis or Opus)."""
    with open(path, "rb") as fh:
        head = fh.read(4096)
        fh.seek(0, 2)
        end = fh.tell()
        fh.seek(max(0, end - 65536))
        tail = fh.read()
    if head[:4] != b"OggS" or len(head) < 28:
        raise MediaRejected("malformed Ogg (no first page)")
    nsegs = head[26]
    packet = head[27 + nsegs:]
    if packet[:7] == b"\x01vorbis" and len(packet) >= 16:
        codec, rate, preskip = "vorbis", struct.unpack("<I", packet[12:16])[0], 0
    elif packet[:8] == b"OpusHead" and len(packet) >= 12:
        codec, rate, preskip = "opus", 48000, struct.unpack("<H", packet[10:12])[0]
    else:
        raise MediaRejected("unsupported Ogg codec (Vorbis and Opus are accepted)")
    last = tail.rfind(b"OggS")
    if rate <= 0 or last < 0 or len(tail) < last + 14:
        raise MediaRejected("malformed Ogg (no final page)")
    granule = struct.unpack("<q", tail[last + 6:last + 14])[0]
    if granule <= preskip:
        raise MediaRejected("malformed Ogg (no audio samples)")
    return {"codec": codec, "sample_rate": rate, "duration_s": round((granule - preskip) / rate, 3)}


def _flac_streaminfo(path: Path) -> dict[str, Any]:
    with open(path, "rb") as fh:
        head = fh.read(42)
    if len(head) < 42 or head[:4] != b"fLaC" or (head[4] & 0x7F) != 0:
        raise MediaRejected("malformed FLAC (no STREAMINFO block)")
    info = head[8:42]
    packed = struct.unpack(">Q", info[10:18])[0]
    rate = packed >> 44
    channels = ((packed >> 41) & 0x7) + 1
    bits = ((packed >> 36) & 0x1F) + 1
    total = packed & 0xFFFFFFFFF
    if rate == 0:
        raise MediaRejected("malformed FLAC (sample rate 0)")
    return {"sample_rate": rate, "channels": channels, "sample_width_bits": bits,
            "duration_s": round(total / rate, 3) if total else None}


# --- text ----------------------------------------------------------------

def _probe_text(path: Path, limits: Limits) -> dict[str, Any]:
    raw = path.read_bytes()
    if len(raw) > limits.max_text_bytes:
        raise MediaRejected(f"text files are limited to {limits.max_text_bytes} bytes")
    if b"\x00" in raw:
        raise MediaRejected("text file contains NUL bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise MediaRejected("text files must be UTF-8") from None
    return {"chars": len(text), "lines": text.count("\n") + 1, "encoding": "utf-8"}


# --- child entry point ---------------------------------------------------

def _main(argv: list[str]) -> int:
    try:
        if argv[0] == "pdf":
            out = _child_pdf(argv[1], int(argv[2]))
        elif argv[0] == "preview":
            out = _child_preview(argv[1], argv[2], argv[3], int(argv[4]))
        else:
            out = {"error": "unknown probe"}
    except Exception as exc:  # noqa: BLE001 - report, never print the content
        out = {"error": f"malformed file ({type(exc).__name__})"}
    sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))


__all__ = ["Limits", "MediaRejected", "Probe", "preview", "probe", "sniff"]

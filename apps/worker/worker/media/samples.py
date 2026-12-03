"""Synthetic media for capability probes and evaluations.

Everything is generated here: images and charts drawn with Pillow, PDFs
written directly (text layer) or from rendered images (scans), speech with
the macOS ``say`` voice. No third-party media, no personal data.
"""

from __future__ import annotations

import io
import random
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

_FONTS = ["/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc",
          "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]


def font(size: int):  # type: ignore[no-untyped-def]
    from PIL import ImageFont

    for f in _FONTS:
        if Path(f).exists():
            return ImageFont.truetype(f, size)
    return ImageFont.load_default(size=size)


def text_image(lines: list[str], *, width: int = 900, size: int = 30, bg: str = "white",
               fg: str = "black", header: tuple[str, tuple[int, int, int]] | None = None,
               noise: float = 0.0, rotate: float = 0.0, seed: int = 0) -> bytes:
    """A screenshot-like image of text lines (optionally a coloured header bar,
    speckle noise and a slight rotation, to imitate a scan)."""
    from PIL import Image, ImageDraw

    f = font(size)
    line_h = int(size * 1.5)
    top = 70 if header else 30
    height = top + line_h * len(lines) + 40
    img = Image.new("RGB", (width, height), bg)
    d = ImageDraw.Draw(img)
    if header:
        d.rectangle([0, 0, width, 54], fill=header[1])
        d.text((20, 10), header[0], font=font(size), fill="white")
    for i, line in enumerate(lines):
        d.text((24, top + i * line_h), line, font=f, fill=fg)
    if noise:
        rng = random.Random(seed)
        px = img.load()
        for _ in range(int(width * height * noise)):
            x, y = rng.randrange(width), rng.randrange(height)
            px[x, y] = (rng.randrange(0, 120),) * 3
    if rotate:
        img = img.rotate(rotate, expand=True, fillcolor=bg)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def bar_chart(title: str, bars: dict[str, float], *, unit: str = "") -> bytes:
    """A labelled bar chart with values printed on the bars."""
    from PIL import Image, ImageDraw

    w, h = 900, 560
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    d.text((30, 20), title, font=font(30), fill="black")
    top, bottom, left = 90, h - 70, 80
    peak = max(bars.values()) or 1
    slot = (w - left - 40) // max(1, len(bars))
    colors = [(66, 110, 220), (230, 120, 40), (40, 160, 90), (200, 60, 90), (120, 80, 200)]
    d.line([left, bottom, w - 30, bottom], fill="black", width=2)
    for i, (label, value) in enumerate(bars.items()):
        x0 = left + i * slot + 20
        x1 = x0 + slot - 40
        y0 = bottom - int((bottom - top) * value / peak)
        d.rectangle([x0, y0, x1, bottom], fill=colors[i % len(colors)])
        d.text((x0, y0 - 34), f"{value:g}{unit}", font=font(24), fill="black")
        d.text((x0, bottom + 12), label, font=font(24), fill="black")
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def solid_shape(shape: str, color: tuple[int, int, int], *, size: int = 400) -> bytes:
    """One coloured shape on white: circle, square or triangle."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (size, size), "white")
    d = ImageDraw.Draw(img)
    m = size // 6
    if shape == "circle":
        d.ellipse([m, m, size - m, size - m], fill=color)
    elif shape == "square":
        d.rectangle([m, m, size - m, size - m], fill=color)
    else:
        d.polygon([(size // 2, m), (size - m, size - m), (m, size - m)], fill=color)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def text_pdf(pages: list[list[str]]) -> bytes:
    """A PDF with a real text layer (Helvetica), one page per list of lines."""
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font_id = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_id = len(objects) + 1 + 2 * len(pages)
    kids = []
    for lines in pages:
        ops = ["BT", "/F1 12 Tf", "16 TL", "72 720 Td"]
        for line in lines:
            esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({esc}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                        b"/Resources << /Font << /F1 %d 0 R >> >> >>" % (pages_id, content, font_id)))
    add(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids)))
    catalog = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, catalog, xref)
    return bytes(out)


def scanned_pdf(pages: list[list[str]], *, noise: float = 0.002, rotate: float = 0.6) -> bytes:
    """A PDF of page *images* (no text layer), like a scan."""
    from PIL import Image

    images = []
    for i, lines in enumerate(pages):
        png = text_image(lines, width=1240, size=34, noise=noise, rotate=rotate, seed=i)
        images.append(Image.open(io.BytesIO(png)).convert("RGB"))
    out = io.BytesIO()
    images[0].save(out, "PDF", save_all=True, append_images=images[1:], resolution=150)
    return out.getvalue()


def speech_wav(text: str, *, voice: str | None = None, rate: int = 175) -> bytes:
    """Synthetic speech (macOS ``say``), 16 kHz mono 16-bit WAV."""
    say = shutil.which("say")
    if not say:
        raise RuntimeError("speech samples need the macOS `say` command (pre-generated copies are committed)")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "s.wav"
        args = [say, "-o", str(out), "--data-format=LEI16@16000", "-r", str(rate)]
        if voice:
            args += ["-v", voice]
        subprocess.run([*args, text], check=True, capture_output=True, timeout=120)  # noqa: S603
        return out.read_bytes()


def describe() -> dict[str, Any]:
    return {"generator": "worker.media.samples", "fonts": [f for f in _FONTS if Path(f).exists()][:1]}

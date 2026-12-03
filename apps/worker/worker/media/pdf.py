"""PDF text extraction and page rendering with PDFium (pypdfium2)."""

from __future__ import annotations

import io
from typing import Any

PROCESSOR = "pdfium-text"
VERSION = "1"

# A page with fewer extracted characters than this is treated as having no
# usable text layer (a scan, or only images): it needs OCR or vision.
MIN_TEXT_CHARS = 20


def extract_pages(data: bytes, max_pages: int) -> dict[str, Any]:
    """Native text per page, without OCR: [{"page", "text", "chars"}]."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        total = len(pdf)
        pages = []
        for i in range(min(total, max_pages)):
            page = pdf[i]
            tp = page.get_textpage()
            text = tp.get_text_range()
            tp.close()
            page.close()
            text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
            pages.append({"page": i + 1, "text": text, "chars": len(text)})
    finally:
        pdf.close()
    return {"page_count": total, "pages": pages, "truncated": total > max_pages}


# Hard ceiling on a rendered page, whatever dpi/max_side the caller asks for:
# 25 Mpx is ~75 MB of RGB (a letter page at 200 dpi is ~3.7 Mpx). Without it a
# page declared 14,400 pt wide rendered to ~40k x 40k px (audit M-1).
MAX_RENDER_PIXELS = 25_000_000


def render_scale(w: float, h: float, dpi: int, max_side: int | None,
                 max_pixels: int = MAX_RENDER_PIXELS) -> float:
    scale = dpi / 72
    if max_side:
        scale = min(scale, max_side / max(w, h))
    if w * h * scale * scale > max_pixels:
        scale = (max_pixels / (w * h)) ** 0.5
    return scale


def render_page_png(data: bytes, page: int, *, dpi: int = 200, max_side: int | None = None) -> bytes:
    """Render one page (1-based) to PNG at ``dpi``, capped by ``max_side`` and
    by ``MAX_RENDER_PIXELS``."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        p = pdf[page - 1]
        w, h = p.get_size()  # points (1/72 in)
        scale = render_scale(w, h, dpi, max_side)
        img = p.render(scale=scale).to_pil().convert("RGB")
        p.close()
    finally:
        pdf.close()
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


# --- isolated execution --------------------------------------------------------
# PDFs are untrusted input. The API already parsed each one in a child process
# at upload; the worker renders and extracts in a child process too, so a PDFium
# crash or hang kills a disposable process (cancellable, with a deadline), not
# the worker.

def render_page_isolated(path: Any, page: int, *, dpi: int = 200, max_side: int | None = None,
                         cancel: Any = None, timeout_s: float | None = None) -> bytes:
    import sys

    from worker.config import get_settings
    from worker.media.proc import run_cancellable

    s = get_settings()
    done = run_cancellable([sys.executable, "-m", "worker.media.pdf", "render", str(path), str(int(page)),
                            str(int(dpi)), str(int(max_side or 0))],
                           slot="pdf", timeout_s=timeout_s or s.processor_timeout_s, cancel=cancel,
                           memory_limit_mb=s.processor_memory_limit_mb)
    if not done.stdout.startswith(b"\x89PNG"):
        from worker.media.proc import ProcessorError

        raise ProcessorError("pdf render produced no image")
    return done.stdout


def extract_pages_isolated(path: Any, max_pages: int, *, cancel: Any = None,
                           timeout_s: float | None = None) -> dict[str, Any]:
    import json
    import sys

    from worker.config import get_settings
    from worker.media.proc import run_cancellable

    s = get_settings()
    done = run_cancellable([sys.executable, "-m", "worker.media.pdf", "text", str(path), str(int(max_pages))],
                           slot="pdf", timeout_s=timeout_s or s.processor_timeout_s, cancel=cancel,
                           memory_limit_mb=s.processor_memory_limit_mb)
    return json.loads(done.stdout)


def _main(argv: list[str]) -> int:
    import json
    import sys
    from pathlib import Path

    cmd, path = argv[0], Path(argv[1])
    data = path.read_bytes()
    if cmd == "render":
        page, dpi, max_side = int(argv[2]), int(argv[3]), int(argv[4]) or None
        sys.stdout.buffer.write(render_page_png(data, page, dpi=dpi, max_side=max_side))
    elif cmd == "text":
        sys.stdout.write(json.dumps(extract_pages(data, int(argv[2]))))
    else:
        return 2
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(_main(sys.argv[1:]))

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


def render_page_png(data: bytes, page: int, *, dpi: int = 200, max_side: int | None = None) -> bytes:
    """Render one page (1-based) to PNG at ``dpi`` (capped by ``max_side``)."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        p = pdf[page - 1]
        w, h = p.get_size()  # points (1/72 in)
        scale = dpi / 72
        if max_side:
            scale = min(scale, max_side / max(w, h))
        img = p.render(scale=scale).to_pil().convert("RGB")
        p.close()
    finally:
        pdf.close()
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()

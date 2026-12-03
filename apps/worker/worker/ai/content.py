"""Typed multimodal message content (Phase 39).

A chat message's ``content`` is either a string (every existing workflow) or a
list of parts::

    {"type": "text", "text": "..."}
    {"type": "image", "artifact_id": "<uuid>", "page": None | int}
    {"type": "document", "artifact_id": "<uuid>", "pages": [1, 2]}
    {"type": "audio", "artifact_id": "<uuid>"}
    {"type": "structured", "data": {...}}

Parts carry artifact *ids*; bytes are loaded only at the moment a provider
call is made (``to_ollama``), so messages can be checkpointed, traced and
queued without binary data. ``image`` with a ``page`` refers to a rendered
page of a PDF artifact.

No provider takes ``document`` or ``audio`` parts directly in this release:
a document node or a transcription node turns them into text or page images
first. Passing one to a model raises ``UnsupportedContentError`` instead of
dropping it.
"""

from __future__ import annotations

import base64
import io
import json
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field

Modality = Literal["text", "image", "document", "audio", "structured"]


class TextPart(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ImagePart(BaseModel):
    type: Literal["image"] = "image"
    artifact_id: str
    page: int | None = Field(default=None, ge=1)


class DocumentPart(BaseModel):
    type: Literal["document"] = "document"
    artifact_id: str
    pages: list[int] = Field(default_factory=list)


class AudioPart(BaseModel):
    type: Literal["audio"] = "audio"
    artifact_id: str


class StructuredPart(BaseModel):
    type: Literal["structured"] = "structured"
    data: Any


Part = TextPart | ImagePart | DocumentPart | AudioPart | StructuredPart
_BY_TYPE: dict[str, type[BaseModel]] = {
    "text": TextPart, "image": ImagePart, "document": DocumentPart, "audio": AudioPart,
    "structured": StructuredPart,
}


class UnsupportedContentError(Exception):
    """A message carries content the chosen model cannot take. Permanent."""


def parse_parts(content: Any) -> list[BaseModel]:
    if isinstance(content, str):
        return [TextPart(text=content)]
    parts = []
    for raw in content or []:
        if isinstance(raw, BaseModel):
            parts.append(raw)
            continue
        kind = (raw or {}).get("type")
        if kind not in _BY_TYPE:
            raise UnsupportedContentError(f"unknown content part type {kind!r}")
        parts.append(_BY_TYPE[kind].model_validate(raw))
    return parts


def modalities(messages: list[dict[str, Any]]) -> set[str]:
    """Input modalities present in a list of messages."""
    found: set[str] = set()
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            if content:
                found.add("text")
            continue
        for p in parse_parts(content):
            found.add(p.type)  # type: ignore[attr-defined]
    return found


def text_of(content: Any) -> str:
    """The text a part list carries (structured data as JSON); for logs, token
    estimates and text-only providers' summaries. Never includes bytes."""
    if isinstance(content, str):
        return content
    out = []
    for p in parse_parts(content):
        if isinstance(p, TextPart):
            out.append(p.text)
        elif isinstance(p, StructuredPart):
            out.append(json.dumps(p.data, default=str))
    return "\n".join(out)


def image_count(messages: list[dict[str, Any]]) -> int:
    return sum(1 for m in messages if not isinstance(m.get("content", ""), str)
               for p in parse_parts(m.get("content")) if isinstance(p, ImagePart))


# --- image loading --------------------------------------------------------------

ImageLoader = Callable[[ImagePart], bytes]


def encode_image(data: bytes, max_side: int) -> bytes:
    """Decode, downscale to ``max_side`` and re-encode as PNG. Re-encoding means
    the model sees pixels, not whatever else the file contained."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        img.load()
        img = img.convert("RGB")
        img.thumbnail((max_side, max_side))
        out = io.BytesIO()
        img.save(out, "PNG")
    return out.getvalue()


def render_pdf_page(data: bytes, page: int, max_side: int) -> bytes:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        if not 1 <= page <= len(pdf):
            raise UnsupportedContentError(f"page {page} is outside the document (1-{len(pdf)})")
        p = pdf[page - 1]
        w, h = p.get_size()
        scale = min(3.0, max_side / max(w, h))
        img = p.render(scale=scale).to_pil().convert("RGB")
        p.close()
    finally:
        pdf.close()
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def to_ollama(messages: list[dict[str, Any]], load_image: ImageLoader) -> list[dict[str, Any]]:
    """Ollama /api/chat form: text in ``content``, images base64 in ``images``."""
    out = []
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            out.append(m)
            continue
        texts, images = [], []
        for p in parse_parts(content):
            if isinstance(p, TextPart):
                texts.append(p.text)
            elif isinstance(p, StructuredPart):
                texts.append(json.dumps(p.data, default=str))
            elif isinstance(p, ImagePart):
                images.append(base64.b64encode(load_image(p)).decode())
            else:
                raise UnsupportedContentError(
                    f"{p.type} parts must be converted first (a document or transcribe node)")  # type: ignore[attr-defined]
        msg = {k: v for k, v in m.items() if k != "content"}
        msg["content"] = "\n\n".join(texts)
        if images:
            msg["images"] = images
        out.append(msg)
    return out


def image_token_estimate(width: int, height: int, max_side: int) -> int:
    """Rough vision-token count for budget reservations: Qwen2.5-VL uses one
    token per 28x28 patch after resizing (reconciled against real usage)."""
    scale = min(1.0, max_side / max(width, height, 1))
    w, h = max(28, int(width * scale)), max(28, int(height * scale))
    return (w // 28 + 1) * (h // 28 + 1)

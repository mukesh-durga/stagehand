"""Text embeddings through Ollama (``/api/embed``), batched, and chunking.

``nomic-embed-text`` embeds text only: images and audio are retrievable
through their extracted text or transcript, not through their pixels or
sound. No cross-modal embedding is claimed.
"""

from __future__ import annotations

import math
import re
from typing import Any

from worker.ai.limits import provider_slot
from worker.config import get_settings

# nomic-embed-text was trained with task prefixes; using them improves retrieval.
DOC_PREFIX = "search_document: "
QUERY_PREFIX = "search_query: "


def chunk_pages(pages: list[dict[str, Any]], *, max_chars: int = 900, overlap: int = 150) -> list[dict[str, Any]]:
    """Split page texts into overlapping chunks that keep their page number.
    Breaks at paragraph, then sentence, then word boundaries."""
    chunks: list[dict[str, Any]] = []
    for page in pages:
        text = re.sub(r"[ \t]+", " ", str(page.get("text") or "")).strip()
        if not text:
            continue
        start = 0
        while start < len(text):
            end = min(len(text), start + max_chars)
            if end < len(text):
                window = text[start:end]
                cut = max(window.rfind("\n\n"), window.rfind(". "), window.rfind("\n"))
                if cut > max_chars // 2:
                    end = start + cut + 1
                else:
                    space = window.rfind(" ")
                    end = start + space if space > max_chars // 2 else end
            piece = text[start:end].strip()
            if piece:
                chunks.append({"page": page.get("page"), "text": piece})
            if end >= len(text):
                break
            start = max(start + 1, end - overlap)
    return chunks


def embed_texts(texts: list[str], *, model: str | None = None, prefix: str = "") -> tuple[list[list[float]], int]:
    """Vectors for ``texts`` in batches; returns (vectors, total latency ms)."""
    from worker.ai.providers.ollama_provider import OllamaProvider

    s = get_settings()
    model = model or s.embedding_model_name
    prov = OllamaProvider(s.ollama_base_url, timeout_s=s.ollama_timeout_s)
    vectors: list[list[float]] = []
    latency = 0
    for i in range(0, len(texts), max(1, s.embedding_batch_size)):
        batch = [prefix + t for t in texts[i:i + s.embedding_batch_size]]
        with provider_slot("ollama", s.processor_timeout_s):
            data = prov.embed(model, batch)
        got = data.get("embeddings") or []
        if len(got) != len(batch):
            raise ValueError(f"embedding model returned {len(got)} vectors for {len(batch)} inputs")
        vectors.extend([float(x) for x in v] for v in got)
        latency += int(data.get("latency_ms") or 0)
    return vectors, latency


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0

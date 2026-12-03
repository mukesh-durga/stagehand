"""Retrieve node: semantic search over the owner's artifacts, with sources.

Config::

    query           the search text; a template over the step input, e.g.
                    "{{transcribe.text}}" (required)
    artifacts       artifacts to index and search (default: all in the run input)
    scope           "run" (default): only those artifacts
                    "library": every artifact this owner has indexed
    topK            results to return (default 4, at most 20)
    minScore        cosine similarity floor (default 0.3)
    embeddingModel  pin an embedding model (must have verified embedding)

Artifacts in the run are indexed first if needed (documents and images
through their native or OCR text, audio through its transcript, text as is).
Results carry their source: artifact, page or time range, and the snippet.
"""

from __future__ import annotations

import time
from typing import Any

from worker.ai import resource_router
from worker.ai.content import UnsupportedContentError
from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.nodes.base import NodeExecutor
from worker.engine.nodes.document_node import DocumentNode
from worker.engine.nodes.media_common import load_artifacts
from worker.engine.nodes.tool_node import render
from worker.media import retrieval
from worker.quotas import charged

SCOPE_NOTE = ("Text embeddings: images are searched through their OCR text and audio through its "
              "transcript, not through pixels or sound.")


def _cite(hit: dict[str, Any], names: dict[str, str]) -> str:
    where = names.get(hit["artifact_id"], hit["artifact_id"][:8])
    if hit["page"] is not None:
        where += f", page {hit['page']}"
    loc = hit.get("locator") or {}
    if "start_ms" in loc:
        where += f", {loc['start_ms'] / 1000:.1f}-{loc['end_ms'] / 1000:.1f} s"
    return where


class RetrieveNode(NodeExecutor):
    node_type = "retrieve"

    def execute(self, node: dict[str, Any], context: ExecutionContext, node_input: Any) -> Any:
        config = node.get("config") or {}
        node_id = node["id"]
        settings = get_settings()
        template = config.get("query")
        rendered = render(template, node_input) if template else None
        query = "" if rendered is None else str(rendered).strip()
        if not query:
            raise UnsupportedContentError("retrieve needs a query (e.g. '{{transcribe.text}}'); it rendered empty")
        query = query[:4000]
        scope = str(config.get("scope") or "run")
        if scope not in ("run", "library"):
            raise UnsupportedContentError("scope must be 'run' or 'library'")
        top_k = max(1, min(int(config.get("topK") or 4), 20))
        min_score = float(config.get("minScore", 0.3))

        from worker.engine.nodes.media_common import resource_mode

        plan = resource_router.plan(["embedding"], mode=resource_mode(config, context), owner_id=context.owner_id,
                                    credential_id=config.get("credentialId") or None,
                                    pinned=config.get("embeddingModel") or None, prefer_role="embedding")
        sel = plan.candidates[0]
        if context.emitter is not None:
            context.emitter.emit("capability_filtered", "success", node_id=node_id, model_name=sel.model,
                                 metadata={**plan.report(), "input_modalities": ["text"]})

        refs = load_artifacts(node_id, config.get("artifacts"), context)
        if scope == "run" and not refs:
            raise UnsupportedContentError("scope 'run' needs artifacts in the run input")
        names = {r.id: r.filename for r in refs}
        indexed = []
        for ref in refs:
            start = time.monotonic()
            chunks: list[dict[str, Any]] = []
            reused = retrieval.indexed_count(ref, sel.model) > 0
            if not reused:
                chunks = self._chunks(ref, context, node_id)
            # Embedding calls use the hosted model: one inference request per
            # indexing batch and per query (audit Q-11).
            if reused or not chunks:  # no embedding call
                res = retrieval.index(ref, chunks, sel.model)
            else:
                res = charged(context.quota, "inference_requests", 1,
                              lambda: retrieval.index(ref, chunks, sel.model))
            indexed.append({"artifact_id": ref.id, "filename": ref.filename, "chunks": res.chunks,
                            "reused": res.reused})
            if context.emitter is not None:
                context.emitter.emit("artifact_indexed", "success", node_id=node_id, model_name=sel.model,
                                     latency_ms=int((time.monotonic() - start) * 1000),
                                     metadata={"artifact_id": ref.id, "chunk_count": res.chunks,
                                               "cache_hit": res.reused, "embed_ms": res.embed_ms})

        found = charged(context.quota, "inference_requests", 1, lambda: retrieval.search(
            context.owner_id or "", query, model=sel.model,
            artifact_ids=[r.id for r in refs] if scope == "run" else None,
            top_k=top_k, min_score=min_score, max_scanned=settings.retrieval_max_chunks_scanned))
        results = []
        for rank, hit in enumerate(found["results"], 1):
            results.append({"rank": rank, **hit, "filename": names.get(hit["artifact_id"]),
                            "citation": _cite(hit, names)})
        if context.emitter is not None:
            context.emitter.emit("retrieval_completed", "success", node_id=node_id, model_name=sel.model, metadata={
                "result_count": len(results), "chunks_scanned": found["scanned"], "scan_capped": found["scan_capped"],
                "top_score": results[0]["score"] if results else None, "scope": scope,
                "embed_ms": found["query_embed_ms"]})
        context_text = "\n\n".join(f"[{r['rank']}] ({r['citation']}) {r['text']}" for r in results)
        return {"type": "retrieval_output", "content_origin": "uploaded_media", "node_id": node_id, "query": query, "results": results,
                "context": context_text, "indexed": indexed, "embedding_model": sel.model,
                "scope": scope, "no_results": not results, "note": SCOPE_NOTE}

    def _chunks(self, ref: Any, context: ExecutionContext, node_id: str) -> list[dict[str, Any]]:
        if ref.kind == "audio":
            from worker.engine.nodes.transcribe_node import _engine, transcript

            t = transcript(ref, _engine().model, "auto", context.cancel_event, context.quota).result
            return retrieval.chunks_from_segments(t["segments"])
        pages = DocumentNode()._pages(ref, "auto", context, node_id)["pages"]
        return retrieval.chunks_from_pages(pages)

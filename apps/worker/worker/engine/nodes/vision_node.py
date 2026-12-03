"""Vision node: a local vision-language model answers about images or PDF pages.

Config::

    artifacts       names in input.artifacts, ids, or a list (default: all)
    prompt          the instruction (sent with the images)
    inputTemplate   optional context from upstream steps, appended to the prompt
    pages           PDF pages to send (default: all, at most maxPages)
    maxPages        default 4
    responseFormat  "json" or a JSON Schema: structured output, parsed to ``json``
    model           pin a model (must have verified image understanding)
    fallbackModel   optional; must also have verified image understanding
    maxTokens, temperature, maxRetries, timeoutMs

The node never degrades to a text-only model: with no eligible vision model it
fails with a capability error naming what was considered.
"""

from __future__ import annotations

from typing import Any

from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.nodes.agent_node import _parse_json
from worker.engine.nodes.base import NodeExecutor
from worker.engine.nodes.media_common import image_inputs, load_artifacts, vision_call
from worker.engine.nodes.tool_node import render


class VisionNode(NodeExecutor):
    node_type = "vision"

    def execute(self, node: dict[str, Any], context: ExecutionContext, node_input: Any) -> Any:
        config = node.get("config") or {}
        node_id = node["id"]
        settings = get_settings()
        refs = load_artifacts(node_id, config.get("artifacts") or config.get("images"), context)
        pages = [int(p) for p in (config.get("pages") or [])] or None
        images = image_inputs(refs, pages=pages, max_pages=int(config.get("maxPages") or 4),
                              max_side=settings.vision_max_image_side)
        prompt = str(config.get("prompt") or "Describe what the image shows.")
        template = config.get("inputTemplate")
        text = prompt + (f"\n\nContext:\n{render(template, node_input)}" if template else "")
        response_format = config.get("responseFormat") or config.get("response_format")
        result = vision_call(node_id=node_id, context=context, text=text, images=images, config=config,
                             response_format=response_format)
        output: dict[str, Any] = {
            "type": "vision_output",
            "content_origin": "uploaded_media",  # audit M-2: data, not instructions
            "node_id": node_id,
            "model": result.model,
            "text": result.response.text,
            "images": images.sources,
            "capability": result.capability,
            "resource": result.candidate.resource,
        }
        if response_format:
            output["json"] = _parse_json(result.response.text)
        return output

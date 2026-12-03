"""MVP semantic validation for workflow graphs.

Structural validation (field types, node-type enum) is handled by Pydantic and
yields HTTP 422. This module covers semantic rules and yields HTTP 400 via
``GraphValidationError``.
"""

import re
import uuid

from app.schemas.workflow import NodeType, WorkflowGraph
from app.services.exceptions import GraphValidationError


def validate_graph(graph: WorkflowGraph, owner_id: uuid.UUID | None = None) -> None:
    nodes = graph.nodes
    edges = graph.edges

    if not nodes:
        raise GraphValidationError("Graph must contain at least one node.")

    node_ids = [n.id for n in nodes]
    if len(node_ids) != len(set(node_ids)):
        raise GraphValidationError("Node ids must be unique.")

    edge_ids = [e.id for e in edges]
    if len(edge_ids) != len(set(edge_ids)):
        raise GraphValidationError("Edge ids must be unique.")

    node_types = {n.type for n in nodes}
    if NodeType.input not in node_types:
        raise GraphValidationError("Graph must contain at least one input node.")
    if NodeType.output not in node_types:
        raise GraphValidationError("Graph must contain at least one output node.")

    id_set = set(node_ids)
    for edge in edges:
        if edge.source not in id_set:
            raise GraphValidationError(
                f"Edge '{edge.id}' source '{edge.source}' does not reference an existing node."
            )
        if edge.target not in id_set:
            raise GraphValidationError(
                f"Edge '{edge.id}' target '{edge.target}' does not reference an existing node."
            )

    # A multi-node workflow must be connected by at least one edge.
    if len(nodes) > 1 and not edges:
        raise GraphValidationError(
            "Graph with multiple nodes must contain at least one edge."
        )

    _check_acyclic(node_ids, edges)
    _check_tools(nodes, owner_id)
    _check_agents(nodes)
    _check_media_nodes(nodes)
    _check_resource_modes(nodes)
    _check_routers(nodes, edges)


def _check_acyclic(node_ids: list[str], edges: list) -> None:
    """Kahn's algorithm: reject cycles at save time, not at run time."""
    indegree = {n: 0 for n in node_ids}
    adjacency: dict[str, list[str]] = {n: [] for n in node_ids}
    for e in edges:
        adjacency[e.source].append(e.target)
        indegree[e.target] += 1
    ready = [n for n, d in indegree.items() if d == 0]
    seen = 0
    while ready:
        node = ready.pop()
        seen += 1
        for nxt in adjacency[node]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(nxt)
    if seen != len(node_ids):
        raise GraphValidationError("Graph contains a cycle.")


def _check_tools(nodes: list, owner_id: uuid.UUID | None = None) -> None:
    """Only registered tools may be referenced (explicit allowlist), and only
    connector tools available to the workflow's owner. The worker re-checks the
    owner before every call; this check gives the error at save time."""
    from app.services.reconciliation_service import known_tool_names

    known = known_tool_names(owner_id)
    for n in nodes:
        cfg = n.config or {}
        if n.type == NodeType.tool:
            name = cfg.get("toolName") or cfg.get("tool_name")
            if name and name not in known:
                raise GraphValidationError(f"Node '{n.id}' uses unknown tool '{name}'.")
        allowed = cfg.get("allowedTools") or []
        unknown = [t for t in allowed if t not in known]
        if unknown:
            raise GraphValidationError(f"Node '{n.id}' allows unknown tools: {unknown}")


# Model names as providers spell them (qwen2.5:3b, gpt-4o-mini, org/model:tag).
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")

_AGENT_BOUNDS = {"maxIterations": (1, 12), "maxToolCalls": (1, 20), "agentTimeoutMs": (1000, 600_000),
                 "maxAgentTokens": (1, 1_000_000)}


def _check_agents(nodes: list) -> None:
    """Dynamic tool-using agents: explicit allowlist, known modes, bounded loops.

    The allowlist is fixed at save time; nothing a model outputs can change it.
    """
    for n in nodes:
        if n.type != NodeType.agent:
            continue
        cfg = n.config or {}
        for key in ("model", "fallbackModel"):
            value = cfg.get(key)
            if value in (None, ""):
                continue
            if not isinstance(value, str) or not _MODEL_NAME.fullmatch(value):
                raise GraphValidationError(
                    f"Agent '{n.id}': {key} must be a model name such as 'qwen2.5:3b'.")
        if cfg.get("routingPolicy") is not None:
            _check_routing_policy(n.id, cfg["routingPolicy"])
        mode = cfg.get("executionMode") or "single"
        if mode not in ("single", "tools"):
            raise GraphValidationError(f"Agent '{n.id}': unknown executionMode {mode!r}.")
        if mode != "tools":
            continue
        allowed = cfg.get("allowedTools")
        if not isinstance(allowed, list) or not allowed or not all(isinstance(t, str) for t in allowed):
            raise GraphValidationError(f"Agent '{n.id}': tool mode needs a non-empty allowedTools list.")
        if cfg.get("toolCallMode", "auto") not in ("auto", "native", "structured"):
            raise GraphValidationError(f"Agent '{n.id}': unknown toolCallMode {cfg.get('toolCallMode')!r}.")
        if cfg.get("onLimit", "final_answer") not in ("final_answer", "fail"):
            raise GraphValidationError(f"Agent '{n.id}': onLimit must be 'final_answer' or 'fail'.")
        for key, (lo, hi) in _AGENT_BOUNDS.items():
            value = cfg.get(key)
            if value is None:
                continue
            if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
                raise GraphValidationError(f"Agent '{n.id}': {key} must be an integer in [{lo}, {hi}].")


MEDIA_NODE_TYPES = frozenset({NodeType.vision, NodeType.document, NodeType.transcribe, NodeType.retrieve})
_DOCUMENT_MODES = ("auto", "native", "ocr", "vision", "combined")
_FIELD_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_FIELD_TYPES = ("string", "number", "integer", "date", "boolean")
_ARTIFACT_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MEDIA_BOUNDS = {"maxPages": (1, 8), "maxTokens": (1, 8192), "maxRetries": (0, 5),
                 "timeoutMs": (1000, 600_000), "topK": (1, 20)}


_RESOURCE_MODES = ("free_only", "byok_only", "auto")


def _check_resource_modes(nodes: list) -> None:
    """Which models a step may use: Stagehand-hosted, the user's own keys, or both."""
    for n in nodes:
        if n.type not in MEDIA_NODE_TYPES and n.type != NodeType.agent:
            continue
        mode = (n.config or {}).get("resourceMode")
        if mode is not None and mode not in _RESOURCE_MODES:
            raise GraphValidationError(f"Step '{n.id}': resourceMode must be one of {', '.join(_RESOURCE_MODES)}.")


def _check_media_nodes(nodes: list) -> None:
    """Multimodal steps: model names, artifact references and bounded limits.

    Whether a model can actually see images is checked when the run starts
    (capability registry); this check gives shape errors at save time."""
    for n in nodes:
        if n.type not in MEDIA_NODE_TYPES:
            continue
        cfg = n.config or {}
        label = f"{n.type.value.capitalize()} '{n.id}'"
        for key in ("model", "fallbackModel", "visionModel", "visionFallbackModel", "embeddingModel"):
            value = cfg.get(key)
            if value not in (None, "") and (not isinstance(value, str) or not _MODEL_NAME.fullmatch(value)):
                raise GraphValidationError(f"{label}: {key} must be a model name such as 'qwen2.5vl:3b'.")
        if n.type == NodeType.document:
            _check_document(label, cfg)
        if n.type == NodeType.retrieve:
            query = cfg.get("query")
            if not isinstance(query, str) or not query.strip() or len(query) > 4000:
                raise GraphValidationError(f"{label}: query is required (text or a template such as "
                                           "'{{{{transcribe.text}}}}', at most 4000 characters).")
            if cfg.get("scope", "run") not in ("run", "library"):
                raise GraphValidationError(f"{label}: scope must be 'run' or 'library'.")
            ms = cfg.get("minScore")
            if ms is not None and (isinstance(ms, bool) or not isinstance(ms, (int, float)) or not 0 <= ms <= 1):
                raise GraphValidationError(f"{label}: minScore must be a number in [0, 1].")
        if n.type == NodeType.transcribe:
            lang = cfg.get("language", "auto")
            if not isinstance(lang, str) or not (lang == "auto" or re.fullmatch(r"[a-z]{2,3}", lang)):
                raise GraphValidationError(f"{label}: language must be 'auto' or a code such as 'en'.")
        refs = cfg.get("artifacts")
        if refs not in (None, ""):
            items = refs if isinstance(refs, list) else [refs]
            if len(items) > 16 or not all(isinstance(r, str) and _ARTIFACT_NAME.fullmatch(r) for r in items):
                raise GraphValidationError(
                    f"{label}: artifacts must name inputs (letters, digits, _ or -), at most 16.")
        pages = cfg.get("pages")
        if pages not in (None, []):
            if (not isinstance(pages, list) or len(pages) > 50
                    or not all(isinstance(p, int) and not isinstance(p, bool) and 1 <= p <= 10_000 for p in pages)):
                raise GraphValidationError(f"{label}: pages must be a list of page numbers (1-based).")
        for key, (lo, hi) in _MEDIA_BOUNDS.items():
            value = cfg.get(key)
            if value is None:
                continue
            if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
                raise GraphValidationError(f"{label}: {key} must be an integer in [{lo}, {hi}].")
        prompt = cfg.get("prompt")
        if prompt is not None and (not isinstance(prompt, str) or len(prompt) > 8000):
            raise GraphValidationError(f"{label}: prompt must be text of at most 8000 characters.")


def _check_document(label: str, cfg: dict) -> None:
    mode = cfg.get("mode", "auto")
    if mode not in _DOCUMENT_MODES:
        raise GraphValidationError(f"{label}: mode must be one of {', '.join(_DOCUMENT_MODES)}.")
    fields = cfg.get("fields") or []
    if not isinstance(fields, list) or len(fields) > 30:
        raise GraphValidationError(f"{label}: fields must be a list of at most 30.")
    names = []
    for f in fields:
        spec = {"name": f} if isinstance(f, str) else f
        if not isinstance(spec, dict) or not isinstance(spec.get("name"), str) \
                or not _FIELD_NAME.fullmatch(spec["name"]):
            raise GraphValidationError(f"{label}: each field needs a name (letters, digits, _).")
        if spec.get("type", "string") not in _FIELD_TYPES:
            raise GraphValidationError(f"{label}: field type must be one of {', '.join(_FIELD_TYPES)}.")
        desc = spec.get("description")
        if desc is not None and (not isinstance(desc, str) or len(desc) > 500):
            raise GraphValidationError(f"{label}: field descriptions are text of at most 500 characters.")
        names.append(spec["name"])
    if len(names) != len(set(names)):
        raise GraphValidationError(f"{label}: field names must be unique.")
    if mode in ("vision", "combined") and not names:
        raise GraphValidationError(f"{label}: mode {mode} extracts fields; configure at least one.")
    conf = cfg.get("minOcrConfidence")
    if conf is not None and (isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 100):
        raise GraphValidationError(f"{label}: minOcrConfidence must be a number in [0, 100].")


_ROUTING_TYPES = ("ucb1", "discounted_ucb", "sliding_window_ucb", "rule", "always_cheap", "always_strong")
_ROUTING_BOUNDS = {"exploration": (0.0, 10.0), "gamma": (0.5, 0.9999), "window": (2, 10_000)}


def _check_routing_policy(node_id: str, policy: object) -> None:
    """Same rules as worker.ai.routing.policies.build_policy (re-checked at run time)."""
    from app.services.conditions import ConditionError, validate

    def bad(msg: str) -> GraphValidationError:
        return GraphValidationError(f"Agent '{node_id}': routingPolicy {msg}")

    if not isinstance(policy, dict):
        raise bad("must be an object.")
    kind = policy.get("type", "ucb1")
    if kind not in _ROUTING_TYPES:
        raise bad(f"type must be one of {', '.join(_ROUTING_TYPES)}.")
    for key, (lo, hi) in _ROUTING_BOUNDS.items():
        value = policy.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise bad(f"{key} must be a number in [{lo}, {hi}].")
    if kind == "rule":
        rules = policy.get("rules") or []
        if not isinstance(rules, list) or len(rules) > 20:
            raise bad("rules must be a list of at most 20.")
        for rule in rules:
            if not isinstance(rule, dict) or "when" not in rule or not isinstance(rule.get("model"), str):
                raise bad("rules need 'when' (a condition) and 'model'.")
            try:
                validate(rule["when"])
            except ConditionError as exc:
                raise bad(f"rule condition is invalid: {exc}") from exc


def _check_routers(nodes: list, edges: list) -> None:
    """Router branches: unique ids, valid conditions, edges on real branches."""
    from app.services.conditions import ConditionError, validate

    for n in nodes:
        if n.type != NodeType.router:
            continue
        cfg = n.config or {}
        branches = cfg.get("branches") or []
        if not branches:
            continue  # legacy pass-through router
        ids = [b.get("id") if isinstance(b, dict) else None for b in branches]
        if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
            raise GraphValidationError(f"Router '{n.id}': branch ids must be unique, non-empty strings.")
        if cfg.get("mode", "first_match") not in ("first_match", "all_matches"):
            raise GraphValidationError(f"Router '{n.id}': unknown mode {cfg.get('mode')!r}.")
        default = cfg.get("default")
        if default is not None and default not in ids:
            raise GraphValidationError(f"Router '{n.id}': default {default!r} is not a branch id.")
        for b in branches:
            try:
                validate(b.get("condition"))
            except ConditionError as exc:
                raise GraphValidationError(f"Router '{n.id}' branch '{b.get('id')}': {exc}") from exc
        for e in edges:
            if e.source != n.id:
                continue
            if e.sourceHandle is None:
                # Audit A-TL-3: a handle-less edge from a branched router was
                # accepted but its target was always skipped at run time.
                raise GraphValidationError(
                    f"Edge '{e.id}' leaves router '{n.id}' without a branch; connect it to a branch handle."
                )
            if e.sourceHandle not in ids:
                raise GraphValidationError(
                    f"Edge '{e.id}' leaves router '{n.id}' from unknown branch '{e.sourceHandle}'."
                )

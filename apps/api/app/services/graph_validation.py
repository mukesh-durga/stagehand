"""MVP semantic validation for workflow graphs.

Structural validation (field types, node-type enum) is handled by Pydantic and
yields HTTP 422. This module covers semantic rules and yields HTTP 400 via
``GraphValidationError``.
"""

from app.schemas.workflow import NodeType, WorkflowGraph
from app.services.exceptions import GraphValidationError


def validate_graph(graph: WorkflowGraph) -> None:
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
    _check_tools(nodes)
    _check_agents(nodes)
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


def _check_tools(nodes: list) -> None:
    """Only registered tools may be referenced (explicit allowlist)."""
    from app.services.reconciliation_service import known_tool_names

    known = known_tool_names()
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

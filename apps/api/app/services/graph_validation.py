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

"""Tool registry and lookup. Only registered tools can run; no shell/network tools."""

from worker.tools.base import Tool
from worker.tools.calculator import CalculatorTool
from worker.tools.evidence import LocateEvidenceTool
from worker.tools.grounding import FieldGroundingTool
from worker.tools.local_data import KbSearchTool, OrderLookupTool
from worker.tools.mock_search import MockSearchTool
from worker.tools.side_effects import MockCreateTicketTool, MockSendNotificationTool


class ToolNotFoundError(Exception):
    """Raised when a workflow references a tool that is not registered."""


_TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in (
        CalculatorTool(),
        MockSearchTool(),
        FieldGroundingTool(),
        LocateEvidenceTool(),
        KbSearchTool(),
        OrderLookupTool(),
        MockCreateTicketTool(),
        MockSendNotificationTool(),
    )
}
_BUILTIN = frozenset(_TOOLS)


def register_tool(tool: Tool) -> None:
    """Add a tool (connector operations, plugins). Names are never replaced."""
    if tool.name in _TOOLS:
        raise ValueError(f"tool {tool.name!r} is already registered")
    _TOOLS[tool.name] = tool


def unregister_tool(name: str) -> None:
    """Remove a dynamically registered tool (tests). Built-ins stay."""
    if name in _BUILTIN:
        raise ValueError(f"{name!r} is a built-in tool")
    _TOOLS.pop(name, None)


def builtin_tool_names() -> list[str]:
    return sorted(_BUILTIN)


def get_tool(name: str) -> Tool:
    tool = _TOOLS.get(name)
    if tool is None:
        raise ToolNotFoundError(f"Unknown tool: {name!r}")
    return tool


def list_tools() -> list[str]:
    return list(_TOOLS)


def describe_tools(*, builtin_only: bool = False) -> list[dict]:
    return [t.describe() for name, t in _TOOLS.items() if not builtin_only or name in _BUILTIN]

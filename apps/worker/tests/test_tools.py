"""Tests for the tool framework and registry."""

import pytest

from worker.tools.base import ToolExecutionError, ToolInputError
from worker.tools.calculator import CalculatorTool, safe_eval
from worker.tools.mock_search import MockSearchTool
from worker.tools.registry import ToolNotFoundError, get_tool, list_tools


def test_registry_has_calculator_and_mock_search():
    names = list_tools()
    assert "calculator" in names
    assert "mock_search" in names


def test_get_tool_unknown_raises():
    with pytest.raises(ToolNotFoundError):
        get_tool("does_not_exist")


def test_calculator_evaluates_expression():
    result = CalculatorTool().execute({"expression": "2 + 3 * 4"})
    assert result["result"] == 14
    assert result["expression"] == "2 + 3 * 4"


def test_calculator_defaults_when_missing():
    result = CalculatorTool().execute({})
    assert result["result"] == 2  # default "1 + 1"


def test_calculator_rejects_unsafe_input():
    with pytest.raises(ToolExecutionError):
        safe_eval("__import__('os').system('ls')")
    with pytest.raises(ToolExecutionError):
        safe_eval("a + b")


def test_mock_search_returns_deterministic_results():
    out = MockSearchTool().execute({"query": "langsmith"})
    assert out["query"] == "langsmith"
    assert len(out["results"]) == 3
    assert out["results"][0]["title"].endswith("langsmith")
    # deterministic
    assert MockSearchTool().execute({"query": "langsmith"}) == out


def test_tool_catalog_file_matches_registry():
    """The API reads its packaged tool_catalog.json; it must match the worker registry."""
    from worker.tools.export_catalog import CATALOG_PATH, render

    assert CATALOG_PATH.read_text() == render(), "run: python -m worker.tools.export_catalog"


def test_side_effect_tools_declare_recovery_metadata():
    from worker.tools.registry import describe_tools

    for t in describe_tools():
        if t["side_effect"]:
            assert t["idempotency"] in {"transactional", "key", "none"}
            assert t["reconciliation"] in {"not_needed", "lookup", "manual"}
            if t["idempotency"] == "none":
                assert t["reconciliation"] != "not_needed"
        else:
            assert t["idempotency"] == "natural"


# --- local data tools (Phase 16) ------------------------------------------------------


def test_kb_search_prefers_rare_terms_over_common_ones():
    """Regression from the Phase 16 probe: "policy" appears in several articles;
    "damaged" in one. Plain term overlap ranked the refund articles first."""
    tool = get_tool("kb_search")
    out = tool.execute(tool.validate_input({"query": "damaged order return policy"}))
    assert out["results"][0]["id"] == "kb-008"
    # Word forms match ("damage" ~ "damaged", "report" ~ "reported").
    out = tool.execute(tool.validate_input({"query": "report damage policy"}))
    assert out["results"][0]["id"] == "kb-008"


def test_kb_search_and_order_lookup_basics():
    kb = get_tool("kb_search")
    assert kb.execute(kb.validate_input({"query": "annual plan refund"}))["results"][0]["id"] == "kb-002"
    assert kb.execute(kb.validate_input({"query": "zzz qqq"}))["results"] == []
    orders = get_tool("order_lookup")
    out = orders.execute(orders.validate_input({"order_id": "A-1003"}))
    assert out["found"] and out["order"]["status"] == "delivered"
    with pytest.raises(ToolInputError):
        orders.validate_input({"order_id": "1003"})

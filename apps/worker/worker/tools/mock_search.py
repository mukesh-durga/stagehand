"""Mock search tool — deterministic fake results (no network)."""

from typing import Any

from pydantic import BaseModel, Field

from worker.tools.base import LenientModel, Tool


class MockSearchInput(LenientModel):
    query: str = Field(default="", max_length=500)


class MockSearchOutput(BaseModel):
    query: str
    results: list[dict[str, Any]]


class MockSearchTool(Tool):
    name = "mock_search"
    description = "Return deterministic fake search results for a query."
    input_model = MockSearchInput
    output_model = MockSearchOutput
    timeout_ms = 2000
    input_schema = {"query": "string"}
    output_schema = {"query": "string", "results": "list"}

    def execute(self, input_data: dict[str, Any]) -> dict[str, Any]:
        query = str(input_data.get("query") or "").strip() or "stagehand"
        results = [
            {
                "title": f"Result {i + 1} for {query}",
                "snippet": f"Deterministic snippet {i + 1} about {query}.",
                "url": f"https://example.com/{query.replace(' ', '-')}/{i + 1}",
            }
            for i in range(3)
        ]
        return {"query": query, "results": results}

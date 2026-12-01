"""Regenerate apps/api/app/data/tool_catalog.json (read by the API) from the registry.

Run: ``python -m worker.tools.export_catalog``. A test fails if the file drifts.
"""

import json
from pathlib import Path

from worker.tools.registry import describe_tools

CATALOG_PATH = (
    Path(__file__).resolve().parents[4] / "apps" / "api" / "app" / "data" / "tool_catalog.json"
)


def render() -> str:
    payload = {
        "_generated_by": "apps/worker: python -m worker.tools.export_catalog",
        "tools": describe_tools(),
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    CATALOG_PATH.write_text(render())
    print(f"wrote {CATALOG_PATH}")

"""Write a tool catalog for the API.

* ``python -m worker.tools.export_catalog`` regenerates the packaged built-in
  catalog, apps/api/app/data/tool_catalog.json (a test fails if it drifts).
* ``python -m worker.tools.export_catalog --integrations FILE --out PATH``
  writes this deployment's connector tools (Phase 25). Point the API at it
  with ``TOOL_CATALOG_EXTRA=PATH`` so workflows may reference them. Secrets are
  not needed or written: connections are validated without their tokens.
"""

import argparse
import json
from pathlib import Path

from worker.tools.registry import describe_tools

CATALOG_PATH = (
    Path(__file__).resolve().parents[4] / "apps" / "api" / "app" / "data" / "tool_catalog.json"
)


def render(tools: list[dict] | None = None, generated_by: str = "python -m worker.tools.export_catalog") -> str:
    payload = {
        "_generated_by": f"apps/worker: {generated_by}",
        "tools": describe_tools(builtin_only=True) if tools is None else tools,
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def connection_catalog(integrations_file: str) -> list[dict]:
    from worker.integrations import connectors  # noqa: F401 - registers the example connectors
    from worker.integrations.config import allowed_hosts, check_egress, read_file
    from worker.integrations.connector import build_connection

    tools = []
    for conn in read_file(integrations_file).connections:
        check_egress(conn, allowed_hosts())
        tools.extend(t.describe() for t in build_connection(conn, secret=None))
    return tools


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--integrations", help="integrations file: export its connector tools instead")
    ap.add_argument("--out", help="output path (default: the API's packaged built-in catalog)")
    args = ap.parse_args()
    if args.integrations:
        if not args.out:
            ap.error("--integrations needs --out")
        text = render(connection_catalog(args.integrations), "export_catalog --integrations")
    else:
        text = render()
    out = Path(args.out) if args.out else CATALOG_PATH
    out.write_text(text)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()

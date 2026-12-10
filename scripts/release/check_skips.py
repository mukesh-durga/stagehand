#!/usr/bin/env python3
"""Fail if a pytest run skipped anything other than the allowed opt-ins.

    python3 scripts/release/check_skips.py results.xml [ALLOWED_REASON_REGEX]

Used by the ARM64 job: with Tesseract, whisper.cpp, ClickHouse, Postgres and
Redis present, the only tests allowed to skip are the live-Ollama opt-ins
(no model is downloaded in CI). Prints passed/failed/skipped counts and every
skipped test with its reason, so a skip is never reported as a pass.
"""

from __future__ import annotations

import os
import re
import sys
import xml.etree.ElementTree as ET

DEFAULT_ALLOWED = r"STAGEHAND_LIVE_VISION|STAGEHAND_OLLAMA_MODEL"


def main() -> int:
    path = sys.argv[1]
    allowed = re.compile(sys.argv[2] if len(sys.argv) > 2 else DEFAULT_ALLOWED)
    cases = list(ET.parse(path).getroot().iter("testcase"))
    skipped, failed, unexpected = [], 0, []
    for c in cases:
        if c.find("failure") is not None or c.find("error") is not None:
            failed += 1
        s = c.find("skipped")
        if s is not None:
            reason = (s.get("message") or "").strip()
            name = f"{c.get('classname')}::{c.get('name')}"
            skipped.append((name, reason))
            if not allowed.search(reason):
                unexpected.append((name, reason))
    passed = len(cases) - failed - len(skipped)
    lines = [f"{os.path.basename(path)}: {passed} passed, {failed} failed, {len(skipped)} skipped"]
    lines += [f"  skipped: {n} ({r})" for n, r in skipped]
    lines += [f"  UNEXPECTED skip: {n} ({r})" for n, r in unexpected]
    print("\n".join(lines))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write("```\n" + "\n".join(lines) + "\n```\n")
    return 1 if unexpected or failed or not cases else 0


if __name__ == "__main__":
    raise SystemExit(main())

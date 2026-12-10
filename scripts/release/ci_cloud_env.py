#!/usr/bin/env python3
"""Write a throwaway cloud-profile .env for CI (the ARM64 stack check).

    python3 scripts/release/ci_cloud_env.py KEYFILE > .env

Starts from .env.cloud.example, keeps every non-secret value as the owner
would deploy it, and replaces each <placeholder> with a freshly generated
random value (or a CI host name). KEYFILE holds the two CREDENTIAL_* lines
printed by scripts/credential_keys.py. The values exist only on the CI runner
for one job; nothing is printed except variable NAMES on stderr.
"""

from __future__ import annotations

import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / ".env.cloud.example"

FIXED = {
    "STAGEHAND_DOMAIN": "localhost",   # Caddy serves localhost with its internal CA
    "ACME_EMAIL": "ops@example.com",
}


def main() -> int:
    keys = dict(line.strip().split("=", 1) for line in Path(sys.argv[1]).read_text().splitlines()
                if line.startswith("CREDENTIAL_"))
    out, replaced = [], []
    for line in EXAMPLE.read_text().splitlines():
        m = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
        if not m or "<" not in m.group(2):
            out.append(line)
            continue
        name = m.group(1)
        if name in keys:
            value = keys[name]
        elif name in FIXED:
            value = FIXED[name]
        elif name == "JWT_SECRET_KEY":
            value = secrets.token_urlsafe(48)
        else:  # passwords, invite codes
            value = secrets.token_urlsafe(32)
        out.append(f"{name}={value}")
        replaced.append(name)
    sys.stdout.write("\n".join(out) + "\n")
    print("generated: " + " ".join(replaced), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

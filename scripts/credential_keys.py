#!/usr/bin/env python3
"""Generate the key pair that protects stored provider credentials (BYOK).

    apps/api/.venv/bin/python scripts/credential_keys.py

Prints two lines for your .env (never commit them):

    CREDENTIAL_PUBLIC_KEY   -> the API (can store credentials, cannot read them)
    CREDENTIAL_PRIVATE_KEY  -> the workers only (open a credential at call time)

Losing the private key makes stored credentials unreadable: users re-enter
their keys. Rotating: generate a new pair, keep the old private key as
CREDENTIAL_PRIVATE_KEY_PREVIOUS until every credential has been re-saved.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))

from app.core.sealedbox import generate_keypair, key_id  # noqa: E402

private, public = generate_keypair()
print(f"CREDENTIAL_PUBLIC_KEY={public}")
print(f"CREDENTIAL_PRIVATE_KEY={private}")
print(f"# key id {key_id(public)}", file=sys.stderr)

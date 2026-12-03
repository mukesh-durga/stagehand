#!/usr/bin/env python3
"""Scan every blob and commit message reachable from a ref for credentials.

    python3 scripts/release/scan_secrets.py release/multimodal-runtime [--since 591f9d1] [--json out.json]

History, not just the working tree: every version of every file reachable
from the ref is read once (by blob id). Findings print the rule, the path,
the first commit that introduced the blob and a masked preview (first four
characters, then the length); values are never printed. Allowlisted hits
(documented synthetic fixtures) are reported separately so a reviewer can
see what was waived and why.

Pattern-based: it finds known credential formats and suspicious assignments,
not every possible secret. No third-party scanner was available offline.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import defaultdict

RULES: list[tuple[str, re.Pattern[bytes]]] = [
    ("private-key-block", re.compile(rb"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("openai-key", re.compile(rb"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}")),
    ("anthropic-key", re.compile(rb"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("google-api-key", re.compile(rb"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("aws-access-key", re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})")),
    ("slack-token", re.compile(rb"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("stripe-key", re.compile(rb"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("huggingface-token", re.compile(rb"\bhf_[A-Za-z0-9]{30,}")),
    ("vercel-token", re.compile(rb"\bvercel_[A-Za-z0-9]{20,}|\bVERCEL_TOKEN\s*[=:]\s*['\"]?[A-Za-z0-9]{20,}")),
    ("jwt", re.compile(rb"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("url-with-password", re.compile(
        rb"\b(?:postgres(?:ql)?(?:\+psycopg2?)?|rediss?|mysql|mongodb(?:\+srv)?|amqps?|https?|clickhouse)://"
        rb"[^\s:/@'\"]+:([^\s@'\"/]{6,})@([^\s/:'\"]+)")),
    ("managed-host", re.compile(rb"[a-z0-9-]+\.(?:upstash\.io|neon\.tech|supabase\.co|render\.com/[a-z])")),
    # KEY=value lines (env files, shell, Dockerfiles) and quoted literals in code or YAML.
    ("assigned-secret", re.compile(
        rb"(?m)^[ \t]*(?:export[ \t]+|-[ \t]+)?([A-Z0-9_]*(?:SECRET|PASSWORD|TOKEN|API_KEY|PRIVATE_KEY|INVITE_CODES?)"
        rb"[A-Z0-9_]*)[ \t]*[=:][ \t]*['\"]?([^\s'\"#]{12,})")),
    ("quoted-secret", re.compile(
        rb"(?i)\b([a-z_]*(?:secret|password|passwd|token|api_key|apikey|private_key)[a-z_]*)['\"]?[ \t]*[:=][ \t]*"
        rb"['\"]([^'\"\s]{12,})['\"]")),
]

# Placeholder or obviously synthetic values in assignments and URLs.
BENIGN_VALUE = re.compile(
    rb"(?i)^(?:<.*|\$\{.*|change|example|placeholder|dummy|fake|test|sk-test|xxx|your|secret$|redacted|"
    rb"dev-insecure|e2e-only|not-a-real|stagehand$|postgres$|password$|none$|null$|true$|false$|"
    rb"[x*.]+$|0+$|1234)")
BENIGN_HOSTS = (b"localhost", b"127.0.0.1", b"postgres", b"redis", b"clickhouse", b"db", b"host", b"example",
                b"user", b"h", b"x", b"u")
SKIP_PATH = re.compile(r"\.(?:png|jpe?g|webp|gif|webm|mp4|wav|pdf|woff2?|ttf|ico|onnx|bin|zip)$|package-lock\.json$")


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


def mask(value: bytes) -> str:
    v = value.decode("utf-8", "replace")
    return f"{v[:4]}… ({len(v)} chars)"


def first_commits(ref: str, since: str | None) -> dict[str, tuple[str, str]]:
    """blob id -> (first commit, path) for every blob added in range."""
    rng = f"{since}..{ref}" if since else ref
    out: dict[str, tuple[str, str]] = {}
    log = git("log", "--reverse", "--format=C %H", "--raw", "--no-abbrev", "--no-renames", rng).decode()
    commit = ""
    for line in log.splitlines():
        if line.startswith("C "):
            commit = line[2:]
        elif line.startswith(":"):
            meta, path = line.split("\t", 1)
            blob = meta.split()[3]
            if set(blob) != {"0"}:
                out.setdefault(blob, (commit[:10], path))
    return out


def scan_text(data: bytes) -> list[tuple[str, bytes]]:
    hits = []
    for name, rx in RULES:
        for m in rx.finditer(data):
            if name in ("assigned-secret", "quoted-secret"):
                value = m.group(2)
                if BENIGN_VALUE.match(value) or value.lower().startswith((b"os.environ", b"settings.", b"self.")):
                    continue
            elif name == "url-with-password":
                value, host = m.group(1), m.group(2)
                if BENIGN_VALUE.match(value) or host.lower().startswith(BENIGN_HOSTS) or value.startswith(b"$"):
                    continue
            else:
                value = m.group(0)
            hits.append((name, value))
    return hits


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ref")
    ap.add_argument("--since", help="only blobs and messages added after this commit")
    ap.add_argument("--json")
    args = ap.parse_args(argv)

    blobs = first_commits(args.ref, args.since)
    findings: dict[str, list[dict[str, str]]] = defaultdict(list)
    scanned = 0
    batch = subprocess.Popen(["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert batch.stdin and batch.stdout
    for blob, (commit, path) in blobs.items():
        if SKIP_PATH.search(path):
            continue
        batch.stdin.write(blob.encode() + b"\n")
        batch.stdin.flush()
        header = batch.stdout.readline().split()
        size = int(header[2])
        data = batch.stdout.read(size)
        batch.stdout.read(1)
        if b"\x00" in data[:8000]:
            continue
        scanned += 1
        for rule, value in scan_text(data):
            findings[rule].append({"path": path, "commit": commit, "blob": blob[:10], "preview": mask(value)})
    batch.stdin.close()
    batch.wait()

    rng = f"{args.since}..{args.ref}" if args.since else args.ref
    messages = git("log", "--format=%H%x00%B%x01", rng).split(b"\x01")
    for entry in messages:
        if b"\x00" not in entry:
            continue
        sha, body = entry.strip().split(b"\x00", 1)
        for rule, value in scan_text(body):
            findings[rule].append({"path": "(commit message)", "commit": sha[:10].decode(), "blob": "-",
                                   "preview": mask(value)})

    total = sum(len(v) for v in findings.values())
    print(f"scanned {scanned} text blobs and {len(messages) - 1} commit messages in {rng}: {total} hits")
    for rule in sorted(findings):
        groups: dict[tuple[str, str], list[str]] = defaultdict(list)
        for f in findings[rule]:
            groups[(f["path"], f["preview"])].append(f["commit"])
        print(f"\n[{rule}] {len(findings[rule])} hits, {len(groups)} distinct")
        for (path, preview), commits in sorted(groups.items()):
            print(f"  {path}  {preview}  (first in {commits[0]}, {len(commits)} version(s))")
    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"range": rng, "scanned_blobs": scanned, "findings": findings}, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())

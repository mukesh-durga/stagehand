#!/usr/bin/env python3
"""Replay unpushed commits onto public history without restricted files.

    python3 scripts/release/sanitize_history.py \
        --base 591f9d1 --source backup/enhancement-iii-2026-12-03 \
        --exclude docs/release/public-release-exclude.txt \
        --branch release/multimodal-runtime --map history-map.tsv

Each commit in ``base..source`` is re-created with the same message, author,
committer and dates, and the same tree minus every excluded path. Every blob
that ever sat at an excluded path is also refused anywhere else in the tree,
so a renamed or copied restricted file cannot slip through. Commits that
become empty (they only touched excluded paths) are dropped.

The source branch is never modified: only new commit objects and the target
branch are written. The script refuses to move an existing target branch
unless ``--force-branch`` is given. Output is deterministic: the same inputs
give the same commit identifiers.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def git(*args: str, env: dict[str, str] | None = None, inp: str | None = None) -> str:
    out = subprocess.run(["git", *args], capture_output=True, text=True, check=True,
                         env={**os.environ, **(env or {})}, input=inp)
    return out.stdout


def excluded_paths(spec: str) -> list[str]:
    lines = Path(spec).read_text().splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]


def restricted_blobs(base: str, source: str, paths: list[str]) -> set[str]:
    raw = git("log", "--format=", "--raw", "--no-abbrev", "--no-renames", f"{base}..{source}", "--", *paths)
    blobs = set()
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 5 and line.startswith(":"):
            blobs.update(b for b in (parts[2], parts[3]) if set(b) != {"0"})
    return blobs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="public commit to build on")
    ap.add_argument("--source", required=True, help="development ref to replay")
    ap.add_argument("--exclude", required=True, help="file listing paths to drop")
    ap.add_argument("--branch", required=True, help="branch to create")
    ap.add_argument("--map", help="write original<TAB>sanitized<TAB>subject here")
    ap.add_argument("--force-branch", action="store_true")
    args = ap.parse_args(argv)

    base = git("rev-parse", "--verify", f"{args.base}^{{commit}}").strip()
    source = git("rev-parse", "--verify", f"{args.source}^{{commit}}").strip()
    if git("merge-base", base, source).strip() != base:
        sys.exit("base is not an ancestor of source")
    if git("rev-list", "--merges", f"{base}..{source}").strip():
        sys.exit("merge commits in range; this script replays linear history only")
    if not args.force_branch and subprocess.run(
            ["git", "rev-parse", "--verify", "-q", f"refs/heads/{args.branch}"], capture_output=True).returncode == 0:
        sys.exit(f"branch {args.branch} exists; pass --force-branch to move it")

    paths = excluded_paths(args.exclude)
    bad = restricted_blobs(base, source, paths)
    commits = git("rev-list", "--reverse", f"{base}..{source}").split()
    print(f"{len(commits)} commits, {len(paths)} excluded paths, {len(bad)} restricted blobs")

    parent, parent_tree = base, git("rev-parse", f"{base}^{{tree}}").strip()
    rows: list[str] = []
    dropped = 0
    with tempfile.TemporaryDirectory() as tmp:
        index = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        for c in commits:
            git("read-tree", c, env=index)
            git("rm", "--cached", "-q", "--ignore-unmatch", "--", *paths, env=index)
            stray = [ln.split("\t", 1)[1] for ln in git("ls-files", "-s", env=index).splitlines()
                     if ln.split()[1] in bad]
            if stray:
                git("rm", "--cached", "-q", "--", *stray, env=index)
                print(f"  {c[:7]}: dropped restricted blob(s) at {stray}")
            tree = git("write-tree", env=index).strip()
            subject = git("log", "-1", "--format=%s", c).strip()
            if tree == parent_tree:
                dropped += 1
                rows.append(f"{c}\t-\t{subject}")
                print(f"  {c[:7]}: empty after filtering, dropped ({subject})")
                continue
            meta = git("log", "-1", "--format=%an%x00%ae%x00%aD%x00%cn%x00%ce%x00%cD", c).rstrip("\n").split("\x00")
            env = dict(zip(("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE",
                            "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE"), meta))
            message = git("cat-file", "commit", c).split("\n\n", 1)[1]
            new = git("commit-tree", tree, "-p", parent, env=env, inp=message).strip()
            rows.append(f"{c}\t{new}\t{subject}")
            parent, parent_tree = new, tree

    git("branch", *(["-f"] if args.force_branch else []), args.branch, parent)
    print(f"{args.branch} -> {parent} ({len(commits) - dropped} commits kept, {dropped} dropped)")
    if args.map:
        Path(args.map).write_text("original\tsanitized\tsubject\n" + "\n".join(rows) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

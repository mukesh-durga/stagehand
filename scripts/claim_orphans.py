"""Assign pre-ownership (owner_id IS NULL) workflows to a user.

Migration 0015 added workflows.owner_id. Existing workflows have no owner and are
invisible to every user until claimed. Nothing is deleted.

Usage (from apps/api):
  .venv/bin/python ../../scripts/claim_orphans.py --email you@example.com [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))

from sqlalchemy import func, select, update  # noqa: E402

from app.db.models.user import User  # noqa: E402
from app.db.models.workflow import Workflow  # noqa: E402
from app.db.postgres import SessionLocal  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == args.email.lower()))
        if user is None:
            raise SystemExit(f"no user with email {args.email}")
        n = db.scalar(select(func.count()).select_from(Workflow).where(Workflow.owner_id.is_(None)))
        print(f"{n} unowned workflow(s) -> {user.email}")
        if not args.dry_run and n:
            db.execute(update(Workflow).where(Workflow.owner_id.is_(None)).values(owner_id=user.id))
            db.commit()
            print("claimed")


if __name__ == "__main__":
    main()

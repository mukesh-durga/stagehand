"""Operator commands (run on the server, never exposed over HTTP).

  python -m app.cli set-role <email> <user|admin>
  python -m app.cli revoke-sessions <email>

Roles are deliberately not changeable through the API: granting admin needs
shell access to the deployment, which is the trust boundary for operators.
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import select

from app.db.models.user import User
from app.db.postgres import SessionLocal
from app.services import auth_service

ROLES = ("user", "admin")


def set_role(email: str, role: str) -> int:
    if role not in ROLES:
        print(f"role must be one of {ROLES}", file=sys.stderr)
        return 2
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email.strip().lower()))
        if user is None:
            print(f"no user {email!r}", file=sys.stderr)
            return 1
        user.role = role
        db.commit()
    # Takes effect on the next request: the role is read from the database.
    print(f"{email}: role={role}")
    return 0


def revoke_sessions(email: str) -> int:
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email.strip().lower()))
        if user is None:
            print(f"no user {email!r}", file=sys.stderr)
            return 1
        n = auth_service.revoke_all(db, user, reason="operator")
    print(f"{email}: revoked {n} session(s)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("set-role")
    p.add_argument("email")
    p.add_argument("role", choices=ROLES)
    p = sub.add_parser("revoke-sessions")
    p.add_argument("email")
    args = ap.parse_args(argv)
    if args.cmd == "set-role":
        return set_role(args.email, args.role)
    return revoke_sessions(args.email)


if __name__ == "__main__":
    raise SystemExit(main())

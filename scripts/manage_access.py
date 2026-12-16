#!/usr/bin/env python
"""
Create and disable sign-ins and integration API keys, on the server. There is no HTTP endpoint for this.

    python scripts/manage_access.py create-user alice --role admin     (asks for the password twice)
    python scripts/manage_access.py set-password alice
    python scripts/manage_access.py disable-user alice                (also signs them out)
    python scripts/manage_access.py enable-user alice                 (also lifts a lock)
    python scripts/manage_access.py create-key acme --scopes upload,documents:read,export --days 90
    python scripts/manage_access.py revoke-key 3
    python scripts/manage_access.py list

Uses DATABASE_URL, like the app.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models.auth import ApiKeyRecord, UserRecord  # noqa: E402
from app.modules import auth  # noqa: E402


def _ask_password() -> str:
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Again: "):
        raise ValueError("the two passwords differ")
    return first


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Manage sign-ins and API keys.")
    sub = ap.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-user")
    create.add_argument("username")
    create.add_argument("--role", required=True, choices=sorted(auth.ROLES))
    for name in ("set-password", "disable-user", "enable-user"):
        sub.add_parser(name).add_argument("username")
    key = sub.add_parser("create-key")
    key.add_argument("client")
    key.add_argument("--scopes", default="upload,documents:read,export")
    key.add_argument("--days", type=int, default=None, help="expire after this many days (default: no expiry)")
    sub.add_parser("revoke-key").add_argument("id", type=int)
    sub.add_parser("list")
    args = ap.parse_args(argv)
    actor = f"cli:{getpass.getuser()}"

    try:
        if args.command == "create-user":
            auth.create_user(args.username, _ask_password(), args.role, actor=actor)
            print(f"created {args.role} {args.username.lower()}")
        elif args.command == "set-password":
            auth.set_password(args.username, _ask_password(), actor=actor)
            print("password changed; the user is signed out")
        elif args.command in ("disable-user", "enable-user"):
            auth.set_user_active(args.username, args.command == "enable-user", actor=actor)
            print("done")
        elif args.command == "create-key":
            key_id, value = auth.create_api_key(args.client, [s.strip() for s in args.scopes.split(",") if s.strip()], args.days, actor=actor)
            print(f"key {key_id} for {args.client.lower()} (shown once, store it in the client's secret store):\n{value}")
        elif args.command == "revoke-key":
            auth.revoke_api_key(args.id, actor=actor)
            print("revoked")
        else:
            with SessionLocal() as session:
                for u in session.scalars(select(UserRecord).order_by(UserRecord.username)):
                    print(f"user  {u.username:24} {u.role:10} {'active' if u.is_active else 'disabled'}")
                for k in session.scalars(select(ApiKeyRecord).order_by(ApiKeyRecord.id)):
                    state = "revoked" if k.revoked_at else "expires " + k.expires_at.date().isoformat() if k.expires_at else "active"
                    print(f"key {k.id:<3} {k.client:24} {','.join(k.scopes):30} {state}")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

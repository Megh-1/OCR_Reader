#!/usr/bin/env python
"""
Count, or delete, the data the retention policy says is due.

    python scripts/apply_retention.py --policy config/retention.json            (counts only: deletes nothing)
    python scripts/apply_retention.py --policy config/retention.json --apply    (deletes; the policy must record an approval)

Copy config/retention.example.json to start a policy. Uses DATABASE_URL, like the app. docs/deployment-security.md describes it.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.modules import retention  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Apply the data retention policy.")
    ap.add_argument("--policy", required=True, type=Path)
    ap.add_argument("--apply", action="store_true", help="delete; without this the run only counts")
    args = ap.parse_args(argv)
    try:
        policy = retention.load_policy(args.policy)
        counts = retention.run(policy, apply=args.apply, actor=f"cli:{getpass.getuser()}")
    except (OSError, ValueError, retention.NotApprovedError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not counts:
        print("the policy sets no retention period: nothing is due")
    for name, count in counts.items():
        print(f"{name:16} {count:>8}  {'deleted' if args.apply else 'due (not deleted)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

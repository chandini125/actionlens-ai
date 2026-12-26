#!/usr/bin/env python3
"""
Safely transfer pre-authentication unowned documents (user_id IS NULL) in
backend/actionlens.db to a specific registered user account.

Usage:
    ./venv/bin/python migrate_legacy_owner.py --username <your_username>
    ./venv/bin/python migrate_legacy_owner.py --email <your_email>
"""
from __future__ import annotations

import argparse
import sys

from database import (
    count_legacy_unowned_documents,
    get_user_with_hash_by_identifier,
    init_db,
    transfer_legacy_documents_to_user,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Assign legacy ActionLens documents to an owner account.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--username", help="Target username")
    group.add_argument("--email", help="Target email address")
    args = parser.parse_args()

    init_db()
    unowned = count_legacy_unowned_documents()
    if unowned == 0:
        print("No unowned legacy documents found. Nothing to transfer.")
        return 0

    ident = args.username or args.email
    user = get_user_with_hash_by_identifier(ident)
    if not user:
        print(f"ERROR: No user found matching '{ident}'. Sign up first, then run this script.", file=sys.stderr)
        return 1

    moved = transfer_legacy_documents_to_user(user["id"])
    print(f"Transferred {moved} legacy document(s) (and their tasks/Q&A) to user '{user['username']}' ({user['email']}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

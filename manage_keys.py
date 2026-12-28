"""Admin CLI for Expense Tracker invite codes and API keys.

Usage:
  python manage_keys.py invite [--days 7]
  python manage_keys.py list
  python manage_keys.py revoke OWNER_ID
"""
import argparse
import sqlite3

from main import DB_PATH, create_invite


def list_keys():
    with sqlite3.connect(DB_PATH) as c:
        rows = c.execute(
            "SELECT owner_id, created_at, revoked FROM api_keys ORDER BY created_at"
        ).fetchall()
    for owner_id, created_at, revoked in rows:
        print(f"{owner_id}\t{created_at}\t{'revoked' if revoked else 'active'}")


def revoke(owner_id):
    with sqlite3.connect(DB_PATH) as c:
        cur = c.execute(
            "UPDATE api_keys SET revoked = 1 WHERE owner_id = ? AND revoked = 0", (owner_id,)
        )
    print(f"Revoked {cur.rowcount} key(s) for {owner_id}.")


def main():
    parser = argparse.ArgumentParser(description="Manage Expense Tracker invites and API keys.")
    sub = parser.add_subparsers(dest="command", required=True)

    invite = sub.add_parser("invite", help="Create a single-use invite code")
    invite.add_argument("--days", type=int, default=7, help="Days until the code expires")

    sub.add_parser("list", help="List registered owners and key status")

    rev = sub.add_parser("revoke", help="Revoke the active API key for an owner")
    rev.add_argument("owner_id")

    args = parser.parse_args()
    if args.command == "invite":
        code, expires_at = create_invite(args.days)
        print(f"Invite code: {code}")
        print(f"Expires at:  {expires_at}")
    elif args.command == "list":
        list_keys()
    elif args.command == "revoke":
        revoke(args.owner_id)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
from __future__ import annotations
import argparse
import getpass
from dotenv import load_dotenv
load_dotenv()
from db import db_cursor
from security import hash_password

ROLES = ("ADMIN", "REQUESTOR", "PIC", "ENGINEER")


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a user for SMK-PH Spare Parts Inventory.")
    parser.add_argument("--username", required=True)
    parser.add_argument("--display-name", required=True)
    parser.add_argument("--role", required=True, choices=ROLES)
    args = parser.parse_args()
    password = getpass.getpass("Password (6+ characters): ")
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        print("ERROR: Passwords do not match.")
        return 1
    try:
        hashed = hash_password(password)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 1
    with db_cursor() as (_, cur):
        cur.execute("INSERT INTO users (username, display_name, email, role, password_hash) VALUES (%s,%s,NULL,%s,%s)",
                    (args.username.strip(), args.display_name.strip(), args.role, hashed))
    print(f"Created {args.role} user '{args.username}'.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())

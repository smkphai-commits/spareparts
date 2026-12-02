from __future__ import annotations

import os
import sys
from decimal import Decimal

from dotenv import load_dotenv

load_dotenv()

from db import db_cursor, fetch_one, init_db
from security import hash_password

DEMO_PARTS = [
    ("BRG-001", "Ball Bearing 6204", "Bearing", "A-01-01", 24, 10, Decimal("185.00"), "SKF Philippines"),
    ("SNS-002", "Proximity Sensor M12", "Electrical", "B-02-01", 4, 8, Decimal("1250.00"), "Omron"),
    ("BLT-003", "Hex Bolt M8 x 30", "Fastener", "A-03-02", 250, 100, Decimal("4.50"), "Local Supplier"),
    ("MTR-004", "AC Motor 1.5 kW", "Motor", "C-01-01", 0, 2, Decimal("6800.00"), "ABB"),
    ("SNS-005", "Photoelectric Sensor", "Electrical", "B-02-02", 12, 5, Decimal("2150.00"), "Keyence"),
    ("BEL-006", "Timing Belt HTD", "Mechanical", "A-04-01", 6, 10, Decimal("420.00"), "Gates"),
]


def seed_demo_parts_if_requested() -> None:
    choice = input("Add illustrative demo spare parts? This is optional. [y/N]: ").strip().lower()
    if choice not in ("y", "yes"):
        print("Demo data skipped. You can add real part records from the app.")
        return
    with db_cursor() as (_, cur):
        cur.execute("SELECT COUNT(*) AS n FROM parts")
        count = int(cur.fetchone()["n"])
        if count:
            print(f"Demo data skipped because the parts table already contains {count} record(s).")
            return
        for row in DEMO_PARTS:
            cur.execute(
                "INSERT INTO parts (part_no, description, category, location, qty_on_hand, min_qty, unit_cost, supplier) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", row,
            )
            part_id = cur.lastrowid
            if row[4] > 0:
                cur.execute(
                    "INSERT INTO stock_transactions (part_id, movement_type, qty, reference_no, notes) "
                    "VALUES (%s,'OPENING',%s,'DEMO-OPENING','Illustrative demo data; replace before production use')",
                    (part_id, row[4]),
                )
    print(f"Inserted {len(DEMO_PARTS)} illustrative demo parts. Review or replace them before using real inventory.")


def create_first_admin_if_needed() -> None:
    """Create the requested bootstrap admin if that username does not exist.

    Existing accounts are preserved. If admin is missing, setup can add this
    requested bootstrap account to an existing installation as well. Its first
    login is restricted to changing the known temporary password.
    """
    existing = fetch_one("SELECT id FROM users WHERE username=%s LIMIT 1", ("admin",))
    if existing:
        print("Administrator username 'admin' already exists; credentials were not changed.")
        return

    username = "admin"
    password = "admin123"
    display_name = "SMK Administrator"
    password_hash = hash_password(password, minimum_length=1)

    try:
        with db_cursor() as (_, cur):
            cur.execute(
                "INSERT INTO users (username, display_name, email, role, password_hash, must_change_password) "
                "VALUES (%s,%s,NULL,'ADMIN',%s,1)",
                (username, display_name, password_hash),
            )
    except Exception as exc:
        print(f"ERROR: Could not create the default administrator ({type(exc).__name__}): {exc}", file=sys.stderr)
        print("Check whether the admin username already exists and review DB permissions.", file=sys.stderr)
        raise SystemExit(3)

    print("\nCreated initial ADMIN account:")
    print("  Username: admin")
    print("  Password: admin123")
    print("SECURITY: First login is restricted to Change Password until the password is changed to 6+ characters.")



def main() -> int:
    db_name = os.getenv("DB_NAME", "spare_parts_inventory")
    print("=" * 66)
    print("SMK-PH SPARE PARTS INVENTORY — FIRST-RUN SETUP")
    print("=" * 66)
    print(f"Database target: {db_name}")
    print("Creating the database if needed and creating missing tables…")
    try:
        init_db()
    except Exception as exc:
        print(f"ERROR: Database initialization failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        print("Check DB_HOST, DB_PORT, DB_USER, DB_PASSWORD and DB_NAME in .env.", file=sys.stderr)
        print("The configured MySQL/MariaDB account must have permission to CREATE DATABASE and CREATE TABLE on first setup.", file=sys.stderr)
        return 1
    print("Database and schema are ready. Existing tables/data are not dropped.")
    seed_demo_parts_if_requested()
    create_first_admin_if_needed()
    print("\nSetup completed. Start the app with RUN_WINDOWS.bat or .venv\\Scripts\\python.exe -m streamlit run app.py.")
    print("Reminder: configure the shared outgoing SMTP account in Admin > Administration > Mail Setup. Configure all notification To/CC recipients, area routing, and each profile's weekly report weekday/time only under Area-based Email Profiles. Global recipient and weekly schedule settings are retired. Engineer approvals are system-only. Manage areas and import the old Excel stock list from Administration > Data Migration.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

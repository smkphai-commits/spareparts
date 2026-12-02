#!/usr/bin/env python3
from __future__ import annotations
import argparse
from dotenv import load_dotenv
load_dotenv()
from db import init_db, db_cursor

DEMO_PARTS = [
    ("BRG-001", "Ball Bearing 6204", "Bearing", "A-01-01", 24, 10, 185.00, "SKF Philippines"),
    ("SNS-002", "Proximity Sensor M12", "Electrical", "B-02-01", 4, 8, 1250.00, "Omron"),
    ("BLT-003", "Hex Bolt M8 x 30", "Fastener", "A-03-02", 250, 100, 4.50, "Local Supplier"),
    ("MTR-004", "AC Motor 1.5 kW", "Motor", "C-01-01", 0, 2, 6800.00, "ABB"),
    ("SNS-005", "Photoelectric Sensor", "Electrical", "B-02-02", 12, 5, 2150.00, "Keyence"),
    ("BEL-006", "Timing Belt HTD", "Mechanical", "A-04-01", 6, 10, 420.00, "Gates"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Create MySQL/MariaDB tables for SMK-PH Spare Parts Inventory.")
    parser.add_argument("--seed-demo", action="store_true", help="Insert illustrative sample parts if the inventory table is empty.")
    args = parser.parse_args()
    init_db()
    print("Database schema created or already present.")
    if args.seed_demo:
        with db_cursor() as (_, cur):
            cur.execute("SELECT COUNT(*) AS n FROM parts")
            if int(cur.fetchone()["n"]) == 0:
                for row in DEMO_PARTS:
                    cur.execute("INSERT INTO parts (part_no, description, category, location, qty_on_hand, min_qty, unit_cost, supplier) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", row)
                    part_id = cur.lastrowid
                    if row[4] > 0:
                        cur.execute("INSERT INTO stock_transactions (part_id, movement_type, qty, reference_no, notes) VALUES (%s,'OPENING',%s,'DEMO-OPENING','Illustrative demo data')", (part_id, row[4]))
                print("Inserted illustrative demo parts. Replace or edit them before production use.")
            else:
                print("Parts table is not empty; demo rows were not inserted.")
    print("Next: create the first administrator using create_user.py, then start Streamlit.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())

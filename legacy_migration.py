"""Safe importer for exported spare-parts XLSX workbooks.

Maps old stock-list columns into the new area + NORMAL/CRITICAL inventory model.
Imports are insert-only by part/item number to avoid silently overwriting current stock.
"""
from __future__ import annotations

import io
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from openpyxl import load_workbook


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"[\r\n\t]+", " ", str(value)).strip()


def _integer(value: Any, default: int = 0) -> int:
    if value is None or _clean(value) == "":
        return default
    try:
        number = int(float(value))
        return max(0, number)
    except (TypeError, ValueError, OverflowError):
        return default


def _price(value: Any) -> tuple[Decimal, str]:
    if value is None:
        return Decimal("0.00"), "PHP"
    raw = _clean(value).replace(",", "")
    currency = "PHP"
    for code in ("JPY", "PHP", "USD", "EUR", "CNY", "SGD"):
        if code in raw.upper():
            currency = code
            break
    match = re.search(r"-?\d+(?:\.\d+)?", raw)
    if not match:
        return Decimal("0.00"), currency
    try:
        return Decimal(match.group(0)).quantize(Decimal("0.01")), currency
    except InvalidOperation:
        return Decimal("0.00"), currency


def _group_from_item_no(item_no: str) -> str:
    # Old export embeds groups like 0001-MOLDING in the item number.
    match = re.match(r"^\s*\d+\s*[-–]\s*(.+?)\s*$", item_no)
    return _clean(match.group(1)).upper() if match else "General"


def parse_legacy_xlsx(file_bytes: bytes) -> dict:
    """Return {'sheet': name, 'rows': [...], 'warnings': [...]} from an old Excel export."""
    workbook = load_workbook(io.BytesIO(file_bytes), data_only=True, read_only=True)
    try:
        selected = None
        header_row_index = None
        headers: list[str] = []
        for worksheet in workbook.worksheets:
            max_scan = min(10, worksheet.max_row or 10)
            for ridx, values in enumerate(worksheet.iter_rows(min_row=1, max_row=max_scan, values_only=True), start=1):
                normalized = [_clean(v).casefold() for v in values]
                if "item no" in normalized and ("part name" in normalized or "description" in normalized):
                    selected = worksheet
                    header_row_index = ridx
                    headers = [_clean(v) for v in values]
                    break
            if selected:
                break
        if not selected or not header_row_index:
            raise ValueError("Could not find a header row containing 'Item No' and 'Part Name' (or Description).")

        index = {_clean(h).casefold(): i for i, h in enumerate(headers) if _clean(h)}

        def get(row: tuple, *names: str) -> Any:
            for name in names:
                pos = index.get(name.casefold())
                if pos is not None and pos < len(row):
                    return row[pos]
            return None

        result = []
        warnings = []
        source_item_counts: dict[str, int] = {}
        allocated_app_item_nos: set[str] = set()
        stock_qty_aliases = ("Remaining Qty", "Remaining Quantity", "After Qty", "Actual Qty", "Qty On Hand", "On Hand Qty", "Current Qty", "Current Quantity", "Quantity")
        stock_qty_source = next((name for name in stock_qty_aliases if name.casefold() in index), "")
        for line_no, values in enumerate(selected.iter_rows(min_row=header_row_index + 1, values_only=True), start=header_row_index + 1):
            source_item_no = _clean(get(values, "Item No", "Item Number")).upper()
            description = _clean(get(values, "Part Name", "Description"))
            if not source_item_no and not description:
                continue
            if not source_item_no or not description:
                warnings.append(f"Row {line_no}: skipped because Item No or Part Name is blank.")
                continue
            occurrence = source_item_counts.get(source_item_no, 0) + 1
            source_item_counts[source_item_no] = occurrence
            item_no = source_item_no
            if item_no in allocated_app_item_nos or occurrence > 1:
                suffix_n = max(2, occurrence)
                candidate = f"{source_item_no}-{suffix_n}"[:80]
                while candidate in allocated_app_item_nos or candidate == source_item_no:
                    suffix_n += 1
                    candidate = f"{source_item_no}-{suffix_n}"[:80]
                item_no = candidate
                warnings.append(f"Row {line_no}: duplicate legacy Item No '{source_item_no}' preserved as unique app Item No '{item_no}'.")
            allocated_app_item_nos.add(item_no)
            cost, currency = _price(get(values, "Unit Price", "Unit Cost"))
            maint = _integer(get(values, "Maintaining Qty", "Maintaining Quantity"))
            order_point = _integer(get(values, "Order Point", "Minimum Stock"))
            qty_on_hand = _integer(get(values, "Remaining Qty", "Remaining Quantity", "After Qty", "Actual Qty", "Qty On Hand", "On Hand Qty", "Current Qty", "Current Quantity", "Quantity"))
            result.append({
                "part_no": item_no[:80],
                "source_item_no": source_item_no[:80],
                "description": description[:255],
                "category": _group_from_item_no(source_item_no)[:100],
                "maker": _clean(get(values, "Maker", "Manufacturer"))[:160],
                "part_number": _clean(get(values, "Part Number", "Model / Part Number"))[:180],
                "unit_cost": cost,
                "unit_cost_currency": currency,
                "machine_used": _clean(get(values, "Machine Used", "Machine"))[:255],
                "supplier": _clean(get(values, "Supplier"))[:200],
                "location": _clean(get(values, "Location", "Storage Location"))[:100] or "Unassigned",
                "lead_time": _clean(get(values, "Leadtime", "Lead Time"))[:100],
                "maintaining_qty": maint,
                "order_point": order_point,
                "min_qty": order_point,
                "order_quantity": _integer(get(values, "Order Quantity", "Order Qty")),
                "qty_on_hand": qty_on_hand,
                "stock_qty_source": stock_qty_source,
                "remarks": _clean(get(values, "Remarks")),
                "machine_status": _clean(get(values, "Status of Machine", "Machine Status"))[:40] or "Active",
            })
        if not result:
            raise ValueError("The workbook was read, but no valid spare-part rows were found.")
        return {"sheet": selected.title, "rows": result, "warnings": warnings}
    finally:
        workbook.close()


def _namespaced_part_no(area: str, original_part_no: str, area_id: int, extra_suffix: str = "") -> str:
    """Build a globally unique app item number when legacy item numbers repeat by area."""
    prefix = re.sub(r"[^A-Z0-9]+", "-", _clean(area).upper()).strip("-") or f"AREA{area_id}"
    suffix = f"-{extra_suffix}" if extra_suffix else ""
    room_for_base = max(1, 80 - len(prefix) - 1 - len(suffix))
    base = _clean(original_part_no).upper()[:room_for_base]
    return f"{prefix[:30]}-{base}{suffix}"[:80]


def _seed_stock_alert_state(cur, part_id: int, available_qty: int, order_point: int) -> None:
    """Treat imported/repaired quantities as baseline; migration itself never emails."""
    if int(available_qty or 0) <= 0:
        status = "OUT_OF_STOCK"
    elif int(available_qty or 0) <= int(order_point or 0):
        status = "LOW_STOCK"
    else:
        status = "OK"
    cur.execute(
        "INSERT INTO stock_alert_state "
        "(part_id,current_status,last_notified_status,transition_key,last_attempt_at,last_notified_at,last_error,updated_at) "
        "VALUES (%s,%s,%s,'',NULL,NULL,'',NOW()) "
        "ON DUPLICATE KEY UPDATE current_status=VALUES(current_status), "
        "last_notified_status=VALUES(last_notified_status), transition_key='', "
        "last_attempt_at=NULL,last_notified_at=NULL,last_error='',updated_at=NOW()",
        (int(part_id), status, status),
    )


def _safe_repair_zero_stock(cur, existing: dict, row: dict, *, source_name: str, actor_user_id: int) -> bool:
    """Repair a wrongly imported zero quantity only when there is no recorded activity."""
    part_id = int(existing["id"])
    source_qty = int(row.get("qty_on_hand") or 0)
    current_qty = int(existing.get("qty_on_hand") or 0)
    if current_qty != 0 or source_qty <= 0:
        return False
    cur.execute("SELECT COUNT(*) AS n FROM stock_transactions WHERE part_id=%s", (part_id,))
    tx_row = cur.fetchone() or {}
    cur.execute("SELECT COUNT(*) AS n FROM withdrawal_requests WHERE part_id=%s", (part_id,))
    req_row = cur.fetchone() or {}
    if int(tx_row.get("n") or 0) != 0 or int(req_row.get("n") or 0) != 0:
        return False
    cur.execute("UPDATE parts SET qty_on_hand=%s, updated_at=NOW() WHERE id=%s AND qty_on_hand=0", (source_qty, part_id))
    if not cur.rowcount:
        return False
    source_col = _clean(row.get("stock_qty_source")) or "current stock quantity"
    cur.execute(
        "INSERT INTO stock_transactions (part_id, movement_type, qty, reference_no, actor_user_id, notes) VALUES (%s,'OPENING',%s,%s,%s,%s)",
        (part_id, source_qty, f"LEGACY-REPAIR-{source_name[:58]}", actor_user_id,
         f"Opening balance repaired from legacy workbook; source column '{source_col}'. Previous import defaulted the unmatched quantity column to zero."),
    )
    _seed_stock_alert_state(cur, part_id, source_qty, int(row.get("order_point") or row.get("min_qty") or 0))
    return True


def import_legacy_rows(rows: list[dict], *, area: str, spare_type: str, actor_user_id: int, source_name: str, area_id: int | None = None, create_new_area: bool = False) -> dict:
    """Import legacy rows, safely repair erroneous zero stock, and namespace cross-area duplicate item numbers.

    The app requires a globally unique parts.part_no. Legacy workbooks may use Item No values
    independently inside each area, so collisions from another area receive an area prefix
    (for example RC-1). Same-area duplicates remain insert-only; safe zero-stock repairs are
    allowed only when no transaction or withdrawal history exists.
    """
    from db import db_cursor, write_audit

    area = _clean(area) or "General"
    spare_type = _clean(spare_type).upper()
    if spare_type not in ("NORMAL", "CRITICAL"):
        raise ValueError("Spare type must be Normal or Critical.")
    added = skipped = repaired = namespaced = protected = 0
    with db_cursor() as (_, cur):
        if area_id is not None:
            cur.execute("SELECT id, area_name, spare_type, active FROM areas WHERE id=%s LIMIT 1", (int(area_id),))
            area_row = cur.fetchone()
            if not area_row or not int(area_row.get("active", 1)):
                raise ValueError("Selected destination area is missing or inactive.")
            area = str(area_row["area_name"])
            spare_type = str(area_row["spare_type"]).upper()
        else:
            area_row = None
            if not create_new_area:
                cur.execute("SELECT id, area_name, spare_type FROM areas WHERE area_name=%s AND spare_type=%s AND active=1 ORDER BY id LIMIT 1", (area, spare_type))
                area_row = cur.fetchone()
            if not area_row:
                cur.execute("INSERT INTO areas (area_name, spare_type) VALUES (%s,%s)", (area, spare_type))
                area_row = {"id": cur.lastrowid, "area_name": area, "spare_type": spare_type}
        area_id = int(area_id if area_id is not None else area_row["id"])

        for row in rows:
            source_part_no = _clean(row.get("part_no")).upper()[:80]
            source_item_no = _clean(row.get("source_item_no") or source_part_no).upper()[:80]
            if not source_part_no:
                skipped += 1
                continue
            cur.execute("SELECT id, part_no, area_id, qty_on_hand FROM parts WHERE part_no=%s LIMIT 1", (source_part_no,))
            exact_existing = cur.fetchone()

            # Re-import to the same area: repair only obvious zero-stock imports that have no activity.
            if exact_existing and int(exact_existing.get("area_id") or 0) == area_id:
                if _safe_repair_zero_stock(cur, exact_existing, row, source_name=source_name, actor_user_id=actor_user_id):
                    repaired += 1
                else:
                    cur.execute("SELECT COUNT(*) AS n FROM stock_transactions WHERE part_id=%s", (int(exact_existing["id"]),))
                    tx_row = cur.fetchone() or {}
                    cur.execute("SELECT COUNT(*) AS n FROM withdrawal_requests WHERE part_id=%s", (int(exact_existing["id"]),))
                    req_row = cur.fetchone() or {}
                    if int(exact_existing.get("qty_on_hand") or 0) == 0 and int(row.get("qty_on_hand") or 0) > 0 and (int(tx_row.get("n") or 0) or int(req_row.get("n") or 0)):
                        protected += 1
                    skipped += 1
                continue

            # Check the original legacy ID too. Duplicate source IDs from a different area must
            # be namespaced even when a duplicate within this workbook has a suffix (for example 1-2).
            raw_existing = None
            if source_item_no != source_part_no:
                cur.execute("SELECT id, part_no, area_id, qty_on_hand FROM parts WHERE part_no=%s LIMIT 1", (source_item_no,))
                raw_existing = cur.fetchone()
            collision_in_other_area = bool(
                (exact_existing and int(exact_existing.get("area_id") or 0) != area_id)
                or (raw_existing and int(raw_existing.get("area_id") or 0) != area_id)
            )
            effective_part_no = source_part_no
            if collision_in_other_area:
                candidate = _namespaced_part_no(area, source_part_no, area_id)
                attempt = 0
                while True:
                    cur.execute("SELECT id, part_no, area_id, qty_on_hand FROM parts WHERE part_no=%s LIMIT 1", (candidate,))
                    candidate_row = cur.fetchone()
                    if not candidate_row:
                        effective_part_no = candidate
                        namespaced += 1
                        break
                    if int(candidate_row.get("area_id") or 0) == area_id:
                        if _safe_repair_zero_stock(cur, candidate_row, row, source_name=source_name, actor_user_id=actor_user_id):
                            repaired += 1
                        else:
                            skipped += 1
                        effective_part_no = ""
                        break
                    attempt += 1
                    suffix = f"A{area_id}" if attempt == 1 else f"A{area_id}-{attempt}"
                    candidate = _namespaced_part_no(area, source_part_no, area_id, suffix)
                if not effective_part_no:
                    continue

            cur.execute(
                "INSERT INTO parts (part_no, description, category, area, area_id, spare_type, maker, part_number, machine_used, lead_time, location, qty_on_hand, min_qty, maintaining_qty, order_point, order_quantity, unit_cost, unit_cost_currency, supplier, remarks, machine_status, active) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1)",
                (effective_part_no, row["description"], row["category"], area, area_id, spare_type, row["maker"], row["part_number"], row["machine_used"], row["lead_time"], row["location"], row["qty_on_hand"], row["min_qty"], row["maintaining_qty"], row["order_point"], row["order_quantity"], row["unit_cost"], row["unit_cost_currency"], row["supplier"], row["remarks"], row["machine_status"]),
            )
            part_id = cur.lastrowid
            if int(row["qty_on_hand"]) > 0:
                source_col = _clean(row.get("stock_qty_source")) or "current stock quantity"
                cur.execute(
                    "INSERT INTO stock_transactions (part_id, movement_type, qty, reference_no, actor_user_id, notes) VALUES (%s,'OPENING',%s,%s,%s,%s)",
                    (part_id, int(row["qty_on_hand"]), f"LEGACY-{source_name[:70]}", actor_user_id, f"Opening balance migrated from {source_name}; source column '{source_col}'."),
                )
            # Imported stock is the baseline, not a withdrawal/adjustment event.
            _seed_stock_alert_state(cur, part_id, int(row["qty_on_hand"]), int(row.get("order_point") or row.get("min_qty") or 0))
            added += 1
        write_audit(cur, "LEGACY_INVENTORY_IMPORTED", f"source={source_name}; area={area}; spare_type={spare_type}; rows={len(rows)}; inserted={added}; repaired_zero_stock={repaired}; namespaced_cross_area_items={namespaced}; skipped_existing={skipped}; protected_with_history={protected}", actor_user_id=actor_user_id)
    return {"inserted": added, "repaired_zero_stock": repaired, "namespaced_cross_area_items": namespaced, "skipped_existing": skipped, "protected_with_history": protected, "source_rows": len(rows), "area": area, "area_id": int(area_id), "spare_type": spare_type}


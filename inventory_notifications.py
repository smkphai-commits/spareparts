from __future__ import annotations

import base64
import hashlib
import html
import os
import re
from datetime import datetime, timedelta
from email.utils import parseaddr
from pathlib import Path

from db import db_cursor, fetch_all, fetch_one
from mail_service import send_email, log_mail_system_event
from report_builder import build_area_weekly_pdf
from inventory_metrics import inventory_value_by_currency, format_inventory_value_by_currency

RECIPIENT_SPLIT_RE = re.compile(r"[,;\n\r]+")
EMAIL_RE = re.compile(r"^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$")
VALID_WEEKDAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
SMK_BLUE = "#387DCE"
SMK_BLUE_DARK = "#173F70"
SMK_PAGE_BG = "#eef1f4"
SMK_BORDER = "#e4e7eb"


def parse_recipients(raw: str | None) -> list[str]:
    """Parse comma, semicolon, or newline-delimited recipient addresses."""
    found: list[str] = []
    seen: set[str] = set()
    for part in RECIPIENT_SPLIT_RE.split(raw or ""):
        value = part.strip()
        if not value:
            continue
        parsed = (parseaddr(value)[1] or value).strip()
        if not EMAIL_RE.fullmatch(parsed):
            raise ValueError(f"Invalid recipient email address: {value}")
        key = parsed.casefold()
        if key not in seen:
            seen.add(key)
            found.append(parsed)
    return found


def classify_stock(available_qty: int, minimum_qty: int) -> str:
    if int(available_qty) <= 0:
        return "OUT_OF_STOCK"
    if int(available_qty) <= int(minimum_qty):
        return "LOW_STOCK"
    return "OK"


def seed_stock_alert_baseline_in_cursor(cur, part_id: int, available_qty: int, order_point: int) -> str:
    """Seed/update one part's baseline without producing an alert email.

    Use inside the same DB transaction as legacy imports and non-alert stock changes.
    """
    status = classify_stock(int(available_qty or 0), int(order_point or 0))
    cur.execute(
        "INSERT INTO stock_alert_state "
        "(part_id,current_status,last_notified_status,transition_key,last_attempt_at,last_notified_at,last_error,updated_at) "
        "VALUES (%s,%s,%s,'',NULL,NULL,'',NOW()) "
        "ON DUPLICATE KEY UPDATE current_status=VALUES(current_status), "
        "last_notified_status=VALUES(last_notified_status), transition_key='', "
        "last_attempt_at=NULL,last_notified_at=NULL,last_error='',updated_at=NOW()",
        (int(part_id), status, status),
    )
    return status


def suggested_order_qty(part: dict) -> int:
    """Use the configured Order Quantity directly for the report's suggested order qty."""
    return max(0, int(part.get("order_quantity") or 0))


def report_stock_status(available_qty: int, order_point: int) -> str:
    """Return the operator-facing stock status used by the weekly email and PDF reports."""
    available = int(available_qty or 0)
    threshold = int(order_point or 0)
    if available <= 0:
        return "Out of Stock"
    if available <= threshold:
        return "Need to Order"
    return "OK"


def weekly_summary_is_due(now: datetime, weekday: str, clock: str) -> bool:
    day = (weekday or "MONDAY").strip().upper()
    if day not in VALID_WEEKDAYS:
        day = "MONDAY"
    try:
        hour_s, minute_s = (clock or "08:00").strip().split(":", 1)
        target_minutes = int(hour_s) * 60 + int(minute_s)
        if not (0 <= int(hour_s) <= 23 and 0 <= int(minute_s) <= 59):
            raise ValueError
    except (ValueError, TypeError):
        target_minutes = 8 * 60
    target_day = VALID_WEEKDAYS.index(day)
    current_minutes = now.hour * 60 + now.minute
    return now.weekday() > target_day or (now.weekday() == target_day and current_minutes >= target_minutes)


def _weekly_schedule_key(now: datetime, weekday: str | None = None, clock: str | None = None) -> str:
    """Stable per-week schedule slot; changing the configured time creates a new slot."""
    # Weekly scheduling is profile-only. The legacy global .env keys are not consulted.
    day = (weekday if weekday is not None else "MONDAY") or "MONDAY"
    day = day.strip().upper()
    if day not in VALID_WEEKDAYS:
        day = "MONDAY"
    clock_value = (clock if clock is not None else "08:00") or "08:00"
    try:
        hour_s, minute_s = clock_value.strip().split(":", 1)
        hour, minute = int(hour_s), int(minute_s)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
    except (ValueError, TypeError):
        hour, minute = 8, 0
    iso = now.isocalendar()
    # 2026-W42-THU-1218 (17 chars), within the DB column's VARCHAR(20).
    return f"{iso.year}-W{iso.week:02d}-{day[:3]}-{hour:02d}{minute:02d}"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)) or default)
    except (TypeError, ValueError):
        return default


def _stock_rows(part_ids: list[int] | tuple[int, ...] | set[int] | None = None) -> list[dict]:
    """Fetch stock rows, optionally scoped to the exact part(s) changed by a workflow action."""
    sql = (
        "SELECT p.*, a.area_name AS area_master_name, a.spare_type AS area_master_spare_type, "
        "(SELECT COALESCE(SUM(r.qty_requested-r.qty_released),0) "
        "FROM withdrawal_requests r WHERE r.part_id=p.id AND r.status IN "
        "('PENDING_ENGINEER','APPROVED_AWAITING_RELEASE')) AS reserved_qty "
        "FROM parts p LEFT JOIN areas a ON a.id=p.area_id WHERE p.active=1"
    )
    params: tuple[int, ...] = ()
    if part_ids is not None:
        ids = sorted({int(value) for value in part_ids if int(value) > 0})
        if not ids:
            return []
        sql += " AND p.id IN (" + ",".join(["%s"] * len(ids)) + ")"
        params = tuple(ids)
    sql += " ORDER BY COALESCE(a.area_name,p.area), COALESCE(a.spare_type,p.spare_type), p.part_no"
    rows = fetch_all(sql, params) if params else fetch_all(sql)
    for row in rows:
        row["area_name"] = str(row.get("area_master_name") or row.get("area") or "General")
        row["effective_spare_type"] = str(row.get("area_master_spare_type") or row.get("spare_type") or "NORMAL").upper()
        row["available_qty"] = int(row.get("qty_on_hand") or 0) - int(row.get("reserved_qty") or 0)
        row["order_point_effective"] = int(row.get("order_point") or row.get("min_qty") or 0)
    return rows


def _area_records() -> list[dict]:
    return fetch_all("SELECT id, area_name, spare_type, active FROM areas WHERE active=1 ORDER BY area_name, spare_type, id")


def _weekly_snapshot(now: datetime | None = None, *, area_ids: set[int] | None = None) -> dict:
    now = now or datetime.now()
    since = now - timedelta(days=7)
    areas_all = _area_records()
    # Scheduled/manual email sends pass the selected profile's area_ids explicitly.
    # A direct report-builder call without a profile scope is an all-active-areas preview
    # helper only; no global .env area selection is consulted.
    configured_area_ids = set(area_ids) if area_ids is not None else {int(a["id"]) for a in areas_all}
    areas = [a for a in areas_all if int(a["id"]) in configured_area_ids]
    # Only active areas that still exist are valid report scopes. A stale/deleted profile
    # route must not silently broaden a scheduled report to unrelated areas.
    report_area_ids = {int(a["id"]) for a in areas}
    parts = [p for p in _stock_rows() if int(p.get("area_id") or 0) in report_area_ids]
    parts_by_area: dict[int, list[dict]] = {int(a["id"]): [] for a in areas}
    for p in parts:
        try:
            aid = int(p.get("area_id") or 0)
        except (TypeError, ValueError):
            aid = 0
        if aid in parts_by_area:
            parts_by_area[aid].append(p)

    area_summary: list[dict] = []
    for area in areas:
        area_id = int(area["id"])
        scoped = parts_by_area.get(area_id, [])
        total = len(scoped)
        with_spare = sum(1 for p in scoped if int(p.get("qty_on_hand") or 0) > 0)
        out = total - with_spare
        area_summary.append({
            "area_id": area_id,
            "area_name": str(area.get("area_name") or "Area"),
            "spare_type": str(area.get("spare_type") or "NORMAL").upper(),
            "area_display": str(area.get("area_name") or "Area"),
            "total_items": total,
            "with_spare": with_spare,
            "out_of_stock": out,
            "availability_percent": (100.0 * with_spare / total) if total else 0.0,
            "units_on_hand": sum(int(p.get("qty_on_hand") or 0) for p in scoped),
            "stock_value_by_currency": inventory_value_by_currency(scoped),
        })

    # Include every active part in the weekly status table so each row can carry
    # one of the three requested labels: OK, Need to Order, or Out of Stock.
    # Parts requiring action are sorted first, then healthy parts alphabetically.
    watchlist = []
    for p in parts:
        avail = int(p.get("available_qty") or 0)
        point = int(p.get("order_point_effective") or 0)
        watchlist.append({
            **p,
            "area_display": f"{p.get('area_name','General')} ({'Critical' if p.get('effective_spare_type') == 'CRITICAL' else 'Normal'})",
            "suggested_order_qty": suggested_order_qty(p),
            "report_stock_status": report_stock_status(avail, point),
        })
    status_order = {"Out of Stock": 0, "Need to Order": 1, "OK": 2}
    watchlist.sort(key=lambda p: (status_order.get(p["report_stock_status"], 9), p.get("area_name", ""), p.get("part_no", "")))

    withdrawal_sql = (
        "SELECT r.id,r.request_no,r.created_at,r.qty_requested,r.machine_no,r.reason,p.area_id, "
        "p.description AS part_description,p.part_number AS manufacturer_part_no, "
        "COALESCE(a.area_name,p.area) AS area_name,COALESCE(a.spare_type,p.spare_type) AS effective_spare_type, "
        "u.display_name AS requestor_name "
        "FROM withdrawal_requests r JOIN parts p ON p.id=r.part_id JOIN users u ON u.id=r.requestor_id "
        "LEFT JOIN areas a ON a.id=p.area_id WHERE r.created_at >= %s"
    )
    withdrawal_params: list[object] = [since]
    if configured_area_ids is not None:
        if report_area_ids:
            marks = ",".join(["%s"] * len(report_area_ids))
            withdrawal_sql += f" AND p.area_id IN ({marks})"
            withdrawal_params.extend(sorted(report_area_ids))
        else:
            withdrawal_sql += " AND 1=0"
    withdrawals = fetch_all(withdrawal_sql + " ORDER BY r.created_at DESC", tuple(withdrawal_params))
    # The weekly email's stock-movement section is limited to transactions
    # originating from Spare Parts Management (part creation/opening stock,
    # receipts, and physical adjustments). Legacy imports and withdrawal ISSUE
    # transactions are intentionally excluded.
    movement_sql = (
        "SELECT t.movement_type, COUNT(*) AS transactions, COALESCE(SUM(t.qty),0) AS units "
        "FROM stock_transactions t JOIN parts p ON p.id=t.part_id WHERE t.created_at >= %s "
        "AND t.movement_type IN ('OPENING','RECEIPT','ADJUSTMENT') "
        "AND COALESCE(t.reference_no,'') NOT LIKE 'LEGACY-%%' "
        "AND COALESCE(t.notes,'') NOT LIKE 'Opening balance migrated from %%' "
        "AND COALESCE(t.reference_no,'') <> 'DEMO-OPENING'"
    )
    movement_params: list[object] = [since]
    if configured_area_ids is not None:
        if report_area_ids:
            marks = ",".join(["%s"] * len(report_area_ids))
            movement_sql += f" AND p.area_id IN ({marks})"
            movement_params.extend(sorted(report_area_ids))
        else:
            movement_sql += " AND 1=0"
    movement_sql += " GROUP BY t.movement_type ORDER BY t.movement_type"
    movement_summary = fetch_all(movement_sql, tuple(movement_params))

    # Fast-moving spares are ranked by distinct withdrawal requests that had an
    # actual ISSUE movement in the last seven days. SUM(t.qty) counts the
    # physical quantities recorded by the stock-release workflow, including
    # partial releases. A fallback transaction key lets non-request-linked
    # ISSUE transactions count as one occurrence each.
    fast_moving_sql = (
        "SELECT p.id AS part_id,p.description AS part_description,p.part_number AS manufacturer_part_no, "
        "COALESCE(a.area_name,p.area) AS area_name, "
        "COALESCE(a.spare_type,p.spare_type) AS effective_spare_type, "
        "COUNT(DISTINCT CASE WHEN t.request_id IS NOT NULL THEN CONCAT('R',t.request_id) "
        "ELSE CONCAT('T',t.id) END) AS withdrawal_occurrences, "
        "COALESCE(SUM(t.qty),0) AS total_withdrawn_qty "
        "FROM stock_transactions t JOIN parts p ON p.id=t.part_id "
        "LEFT JOIN areas a ON a.id=p.area_id "
        "WHERE t.created_at >= %s AND t.movement_type='ISSUE'"
    )
    fast_moving_params: list[object] = [since]
    if configured_area_ids is not None:
        if report_area_ids:
            marks = ",".join(["%s"] * len(report_area_ids))
            fast_moving_sql += f" AND p.area_id IN ({marks})"
            fast_moving_params.extend(sorted(report_area_ids))
        else:
            fast_moving_sql += " AND 1=0"
    fast_moving_sql += (
        " GROUP BY p.id,p.description,p.part_number,p.area_id,p.area,p.spare_type,a.area_name,a.spare_type "
        "ORDER BY withdrawal_occurrences DESC,total_withdrawn_qty DESC,p.description ASC LIMIT 5"
    )
    fast_moving = fetch_all(fast_moving_sql, tuple(fast_moving_params))

    recent_sql = (
        "SELECT t.created_at,p.part_no,p.description,t.movement_type,t.qty,t.reference_no, "
        "COALESCE(a.area_name,p.area) AS area_name "
        "FROM stock_transactions t JOIN parts p ON p.id=t.part_id LEFT JOIN areas a ON a.id=p.area_id "
        "WHERE t.created_at >= %s "
        "AND t.movement_type IN ('OPENING','RECEIPT','ADJUSTMENT') "
        "AND COALESCE(t.reference_no,'') NOT LIKE 'LEGACY-%%' "
        "AND COALESCE(t.notes,'') NOT LIKE 'Opening balance migrated from %%' "
        "AND COALESCE(t.reference_no,'') <> 'DEMO-OPENING'"
    )
    recent_params: list[object] = [since]
    if configured_area_ids is not None:
        if report_area_ids:
            marks = ",".join(["%s"] * len(report_area_ids))
            recent_sql += f" AND p.area_id IN ({marks})"
            recent_params.extend(sorted(report_area_ids))
        else:
            recent_sql += " AND 1=0"
    recent = fetch_all(recent_sql + " ORDER BY t.created_at DESC LIMIT 60", tuple(recent_params))

    pending_sql = ("SELECT r.status, COUNT(*) AS count FROM withdrawal_requests r JOIN parts p ON p.id=r.part_id "
                   "WHERE r.status IN ('PENDING_ENGINEER','APPROVED_AWAITING_RELEASE')")
    pending_params: list[object] = []
    if configured_area_ids is not None:
        if report_area_ids:
            marks = ",".join(["%s"] * len(report_area_ids))
            pending_sql += f" AND p.area_id IN ({marks})"
            pending_params.extend(sorted(report_area_ids))
        else:
            pending_sql += " AND 1=0"
    pending = fetch_all(pending_sql + " GROUP BY r.status", tuple(pending_params))
    pending_map = {str(row["status"]): int(row["count"]) for row in pending}
    valuation_by_currency = inventory_value_by_currency(parts)
    units = sum(int(p.get("qty_on_hand") or 0) for p in parts)
    return {
        "now": now, "since": since, "parts": parts, "areas": areas, "parts_by_area": parts_by_area,
        "area_summary": area_summary, "watchlist": watchlist, "withdrawals": withdrawals,
        "fast_moving": fast_moving, "movement_summary": movement_summary, "recent": recent, "pending_map": pending_map,
        "valuation_by_currency": valuation_by_currency, "units": units,
    }


def _area_withdrawals(snapshot: dict, area_id: int) -> list[dict]:
    return [r for r in snapshot["withdrawals"] if int(r.get("area_id") or 0) == int(area_id)]


def _email_logo_html() -> str:
    logo_path = Path(__file__).resolve().parent / "assets" / "smk_logo.png"
    try:
        raw = logo_path.read_bytes()
        return f'<img src="data:image/png;base64,{base64.b64encode(raw).decode("ascii")}" alt="SMK" height="26" style="display:block;border:0;" />'
    except Exception:
        return f'<div style="font-family:Arial,Helvetica,sans-serif;font-weight:700;color:{SMK_BLUE};font-size:18px;">SMK-PH</div>'


def _email_wrap(inner_html: str, preheader: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"></head>
<body style="margin:0;padding:0;background:{SMK_PAGE_BG};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{html.escape(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{SMK_PAGE_BG};padding:16px 0;width:100%;"><tr><td align="center" style="padding:0 8px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:1200px;width:100%;background:#fff;border-radius:12px;overflow:hidden;border:1px solid {SMK_BORDER};">
<tr><td style="background:#fff;padding:16px 32px;border-bottom:3px solid {SMK_BLUE};">{_email_logo_html()}</td></tr>
<tr><td style="background:{SMK_BLUE};padding:24px 32px;"><div style="font-family:Arial,Helvetica,sans-serif;color:#fff;font-size:21px;font-weight:700;">SMK-PH Spare Parts Weekly Summary</div>
<div style="font-family:Arial,Helvetica,sans-serif;color:#DCE9FA;font-size:13px;margin-top:5px;">{html.escape(preheader)}</div></td></tr>
<tr><td style="padding:24px 32px 28px;font-family:Arial,Helvetica,sans-serif;color:#20354a;">{inner_html}</td></tr></table>
<p style="font-family:Arial,Helvetica,sans-serif;font-size:11px;color:#9aa5b1;text-align:center;margin:16px 0 0;">Automated SMK-PH Spare Parts Inventory report. Please contact the system administrator for questions.</p>
</td></tr></table></body></html>"""


def _section_title(title: str) -> str:
    return f'<h3 style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#1f2937;border-left:4px solid {SMK_BLUE};padding-left:10px;margin:24px 0 10px;">{html.escape(title)}</h3>'


def _table_html(
    headers: list[str],
    rows: list[list[object]],
    *,
    max_rows: int | None = None,
    compact: bool = False,
    column_widths: list[str] | None = None,
) -> str:
    """Render an email-safe table with numeric columns aligned consistently.

    Email clients generally don't inherit alignment from <th> to <td>, so each
    numeric body cell receives its own right-alignment and tabular numeral style.
    Optional width hints are used only for tables with a known stable layout.
    """
    numeric_headers = {
        "Total Items", "With Spare", "Out of Stock", "Availability %", "Order Qty",
        "On Hand", "Available", "Maintaining", "Suggested Replenishment Qty",
        "Suggested Replenishment Qty (Order Qty)", "Qty Requested", "Qty Released",
        "No. of Withdrawals", "Total Qty Withdrawn (Week)", "Quantity",
    }
    head_padding = "7px 5px" if compact else "10px 12px"
    body_padding = "6px 5px" if compact else "8px 12px"
    font_size = "10px" if compact else "12px"
    layout_style = "table-layout:fixed;" if compact else ""
    header_font_size = "9px" if compact else "11px"
    colgroup = ""
    if column_widths and len(column_widths) == len(headers):
        colgroup = "<colgroup>" + "".join(
            f'<col style="width:{html.escape(str(width), quote=True)};">' for width in column_widths
        ) + "</colgroup>"
    header_cells = []
    for index, header in enumerate(headers):
        numeric = header in numeric_headers
        width_style = f'width:{html.escape(str(column_widths[index]), quote=True)};' if column_widths and len(column_widths) == len(headers) else ""
        header_cells.append(
            f'<th style="{width_style}padding:{head_padding};text-align:{"right" if numeric else "left"};vertical-align:bottom;background:{SMK_BLUE};color:#fff;font-size:{header_font_size};text-transform:uppercase;letter-spacing:.02em;word-break:normal;overflow-wrap:break-word;">{html.escape(header)}</th>'
        )
    header_html = "".join(header_cells)
    actual = rows if max_rows is None else rows[:max_rows]
    body = []
    status_col = headers.index("Status") if "Status" in headers else -1
    status_colors = {"out of stock": "#C62828", "need to order": "#8A6D00", "ok": "#237A3B"}
    for row_i, row in enumerate(actual):
        bg = "#f8fafc" if row_i % 2 else "#ffffff"
        cells_list = []
        for cell_i, value in enumerate(row):
            value_text = str(value if value is not None else "")
            header = headers[cell_i] if cell_i < len(headers) else ""
            numeric = header in numeric_headers
            color = status_colors.get(value_text.casefold(), "#334155") if cell_i == status_col else "#334155"
            weight = "font-weight:700;" if cell_i == status_col else ""
            alignment = "right" if numeric else "left"
            numeric_style = "white-space:nowrap;font-variant-numeric:tabular-nums;" if numeric else "overflow-wrap:anywhere;"
            width_style = f'width:{html.escape(str(column_widths[cell_i]), quote=True)};' if column_widths and len(column_widths) == len(headers) else ""
            cells_list.append(
                f'<td style="{width_style}padding:{body_padding};border-bottom:1px solid #eef1f4;background:{bg};font-size:{font_size};color:{color};{weight}text-align:{alignment};vertical-align:middle;{numeric_style}">{html.escape(value_text)}</td>'
            )
        body.append("<tr>" + "".join(cells_list) + "</tr>")
    if not body:
        body.append(f'<tr><td colspan="{len(headers)}" style="padding:12px;color:#718096;font-size:12px;">No records for this period.</td></tr>')
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{layout_style}border:1px solid #eef1f4;border-radius:8px;border-collapse:collapse;margin-bottom:8px;width:100%;">{colgroup}<thead><tr>{header_html}</tr></thead><tbody>{"".join(body)}</tbody></table>'


def _area_summary_plain_rows(rows: list[list[object]]) -> list[str]:
    """Align the plain-text inventory-area summary using padded columns."""
    headers = ["Area", "Spare type", "Total Items", "With Spare", "Out of Stock", "Availability %"]
    widths = [22, 12, 11, 11, 12, 15]
    numeric_indices = {2, 3, 4, 5}
    def format_row(row: list[object]) -> str:
        cells = []
        for index, width in enumerate(widths):
            value = str(row[index] if index < len(row) and row[index] is not None else "")
            value = value[:width]
            cells.append(value.rjust(width) if index in numeric_indices else value.ljust(width))
        return " | ".join(cells)
    return [format_row(headers)] + [format_row(row) for row in rows]

def _area_summary_rows(snapshot: dict) -> list[list[object]]:
    return [[
        r["area_display"], r["spare_type"].title(), r["total_items"], r["with_spare"],
        r["out_of_stock"], f'{r["availability_percent"]:.1f}%',
    ] for r in snapshot["area_summary"]]


def _watchlist_rows(snapshot: dict, *, area_id: int | None = None) -> list[list[object]]:
    """Return only actionable watchlist rows (Out of Stock and Need to Order)."""
    rows = []
    for p in snapshot["watchlist"]:
        if area_id is not None and int(p.get("area_id") or 0) != int(area_id):
            continue
        status = p.get("report_stock_status") or report_stock_status(
            int(p.get("available_qty") or 0), int(p.get("order_point_effective") or p.get("order_point") or p.get("min_qty") or 0)
        )
        if status not in {"Out of Stock", "Need to Order"}:
            continue
        rows.append([
            p.get("area_display", p.get("area_name", "General")),
            p.get("part_no", ""),
            p.get("description", ""),
            p.get("part_number", "") or "-",
            p.get("available_qty", 0),
            p.get("maintaining_qty", 0),
            p.get("suggested_order_qty", suggested_order_qty(p)),
            status,
            p.get("supplier", "") or "-",
        ])
    return rows


def _format_report_date(value: object) -> str:
    if isinstance(value, datetime):
        return value.strftime("%d %b %Y %H:%M")
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.strftime("%d %b %Y %H:%M")
    except ValueError:
        return raw[:16]


def _withdrawal_rows(snapshot: dict, *, area_id: int | None = None) -> list[list[object]]:
    """Return the requested seven-column withdrawal detail table for weekly mail/PDF reports."""
    rows: list[list[object]] = []
    for r in snapshot.get("withdrawals", []):
        if area_id is not None and int(r.get("area_id") or 0) != int(area_id):
            continue
        spare_type = str(r.get("effective_spare_type") or "NORMAL").strip().upper()
        if spare_type not in {"NORMAL", "CRITICAL"}:
            spare_type = "NORMAL"
        rows.append([
            _format_report_date(r.get("created_at")),
            r.get("requestor_name") or "-",
            r.get("area_name") or "General",
            spare_type.title(),
            r.get("part_description") or "-",
            r.get("manufacturer_part_no") or "-",
            int(r.get("qty_requested") or 0),
            r.get("machine_no") or "-",
            r.get("reason") or "-",
        ])
    return rows


def _fast_moving_rows(snapshot: dict) -> list[list[object]]:
    """Return the weekly top five parts ranked by distinct physical withdrawal occurrences."""
    rows: list[list[object]] = []
    for item in snapshot.get("fast_moving", [])[:5]:
        spare_type = str(item.get("effective_spare_type") or "NORMAL").strip().upper()
        if spare_type not in {"NORMAL", "CRITICAL"}:
            spare_type = "NORMAL"
        rows.append([
            item.get("part_description") or "-",
            item.get("manufacturer_part_no") or "-",
            item.get("area_name") or "General",
            spare_type.title(),
            int(item.get("withdrawal_occurrences") or 0),
            int(item.get("total_withdrawn_qty") or 0),
        ])
    return rows


def build_weekly_summary(now: datetime | None = None, *, area_ids: set[int] | None = None, profile_name: str | None = None) -> tuple[str, str, str]:
    """Return the exact subject, plain text, and SMK-style HTML used for the weekly email."""
    now = now or datetime.now()
    snap = _weekly_snapshot(now) if area_ids is None else _weekly_snapshot(now, area_ids=area_ids)
    week = f"{snap['since']:%d %b %Y} to {now:%d %b %Y}"
    if profile_name and profile_name.strip():
        subject = f"SMK-PH Spare Parts Monitoring - {profile_name.strip()} - Weekly Summary Report - {now:%Y-%m-%d %H:%M}"
    else:
        subject = f"SMK-PH Spare Parts Monitoring - Weekly Summary Report - {now:%Y-%m-%d %H:%M}"

    low_count = sum(1 for p in snap["parts"] if p["available_qty"] > 0 and p["available_qty"] <= p["order_point_effective"])
    out_count = sum(1 for p in snap["parts"] if p["available_qty"] <= 0)
    overview = [
        ("Active part numbers", str(len(snap["parts"]))),
        ("Units on hand", f"{snap['units']:,}"),
        ("Inventory value (by currency)", format_inventory_value_by_currency(snap["valuation_by_currency"])),
        ("Need to order", str(low_count)),
        ("Out-of-stock parts", str(out_count)),
        ("Pending engineer approval", str(snap["pending_map"].get("PENDING_ENGINEER", 0))),
        ("Approved awaiting release", str(snap["pending_map"].get("APPROVED_AWAITING_RELEASE", 0))),
        ("Withdrawal requests created in period", str(len(snap["withdrawals"]))),
    ]
    text_lines = ["SMK-PH SPARE PARTS - WEEKLY INVENTORY SUMMARY", f"Period: {week}", ""]
    text_lines.extend(f"{label}: {value}" for label, value in overview)
    text_lines.extend(["", "INVENTORY STATUS BY AREA"])
    text_lines.extend(_area_summary_plain_rows(_area_summary_rows(snap)))
    text_lines.extend(["", "REPLENISHMENT WATCHLIST", "Area | Item No. | Description | Part No. | Available | Maintaining | Suggested Replenishment Qty (Order Qty) | Status | Supplier"])
    for row in _watchlist_rows(snap):
        text_lines.append(" | ".join(str(x) for x in row))
    text_lines.extend(["", "WITHDRAWAL SUMMARY - LAST 7 DAYS", "Date | Requestor | Area | Type | Description | Part No. | Qty Requested | Machine Used | Reason for Withdrawal"])
    withdrawal_rows = _withdrawal_rows(snap)
    text_lines.extend([" | ".join(str(x) for x in row) for row in withdrawal_rows] or ["No withdrawal requests were created in the last 7 days."])
    text_lines.extend(["", "TOP FIVE FAST-MOVING SPARES - LAST 7 DAYS", "Description | Part No. | Area | Type | No. of Withdrawals | Total Qty Withdrawn (Week)"])
    fast_moving_rows = _fast_moving_rows(snap)
    text_lines.extend([" | ".join(str(x) for x in row) for row in fast_moving_rows] or ["No physical withdrawals were recorded in the last 7 days."])
    text_lines.extend(["", "STOCK MOVEMENTS FROM SPARE PARTS MANAGEMENT - LAST 7 DAYS"])
    text_lines.extend([f"{r.get('created_at')} | {r.get('area_name')} | {r.get('movement_type')} | {r.get('part_no')} - {r.get('description')} | Qty {r.get('qty')} | Ref {r.get('reference_no')}" for r in snap["recent"]] or ["No stock movements in the last 7 days."])
    text_lines.extend(["", "Area-specific PDF reports are attached. Each PDF includes the area's inventory snapshot and withdrawal summary for the same period.", "SMK-PH Spare Parts Inventory"])
    text_body = "\n".join(text_lines)

    inner: list[str] = []
    inner.append(f'<div style="font-size:12px;color:#5b6472;margin-bottom:16px;">Reporting period: <b>{html.escape(week)}</b></div>')
    cards = [
        ("Part Numbers", f"{len(snap['parts']):,}"),
        ("Units On Hand", f"{snap['units']:,}"),
        ("Inventory Value (by currency)", format_inventory_value_by_currency(snap["valuation_by_currency"])),
        ("Need to Order / Out of Stock", f"{low_count} / {out_count}"),
    ]
    card_html = "".join(f'<td width="25%" style="padding:10px 12px;border:1px solid #e4eaf1;background:#f8fafc;"><div style="font-size:10px;color:#718096;">{html.escape(label)}</div><div style="font-size:18px;font-weight:700;color:{SMK_BLUE_DARK};margin-top:3px;">{html.escape(value)}</div></td>' for label, value in cards)
    inner.append(f'<table role="presentation" width="100%" cellpadding="0" cellspacing="5"><tr>{card_html}</tr></table>')
    inner.append('<div style="font-size:11px;color:#718096;margin-top:2px;">Inventory value is calculated as unit cost × on-hand quantity and subtotaled separately by recorded currency. No currency conversion is applied.</div>')
    inner.append(_section_title("Inventory status by area"))
    inner.append(_table_html(
        ["Area", "Spare type", "Total Items", "With Spare", "Out of Stock", "Availability %"],
        _area_summary_rows(snap),
        column_widths=["22%", "16%", "12%", "12%", "15%", "23%"],
    ))
    inner.append('<div style="font-size:11px;color:#718096;margin-top:3px;">Each part number counts once. With Spare = on-hand quantity greater than zero; Out of Stock = on-hand quantity equals zero. Maintaining quantity does not change this percentage.</div>')
    inner.append(_section_title("Replenishment Watchlist"))
    inner.append(_table_html(["Area", "Item No.", "Description", "Part No.", "Available", "Maintaining", "Suggested Replenishment Qty", "Status", "Supplier"], _watchlist_rows(snap)))
    inner.append('<div style="font-size:12px;color:#718096;margin-top:4px;">This watchlist includes only parts marked Out of Stock (red) or Need to Order (dark yellow). OK parts are omitted from the email watchlist. Available is on-hand stock less quantities reserved for pending/approved withdrawals. Suggested Replenishment Qty uses the configured Order Quantity.</div>')
    inner.append(_section_title("Withdrawal summary - last 7 days"))
    inner.append(_table_html(["Date", "Requestor", "Area", "Type", "Description", "Part No.", "Qty Requested", "Machine Used", "Reason for Withdrawal"], withdrawal_rows, max_rows=200))
    inner.append(_section_title("Top five fast-moving spares - last 7 days"))
    fast_moving_rows = _fast_moving_rows(snap)
    inner.append(_table_html(["Description", "Part No.", "Area", "Type", "No. of Withdrawals", "Total Qty Withdrawn (Week)"], fast_moving_rows))
    inner.append('<div style="font-size:12px;color:#718096;margin-top:4px;">Fast-moving ranking counts distinct physical withdrawal requests recorded as stock ISSUE transactions during the last 7 days. Total Qty Withdrawn sums the quantity physically released during the same period.</div>')
    inner.append(_section_title("Stock movements from Spare Parts Management - last 7 days"))
    inner.append(_table_html(["Area", "Movement", "Part", "Quantity", "Reference", "Date"], [[
        r.get("area_name", ""), r.get("movement_type", ""), f"{r.get('part_no','')} - {r.get('description','')}",
        r.get("qty", 0), r.get("reference_no", ""), r.get("created_at", ""),
    ] for r in snap["recent"]], max_rows=60))
    inner.append('<p style="font-size:12px;color:#5b6472;margin-top:20px;">Area-by-area withdrawal summaries are attached as individual PDF files.</p>')
    html_body = _email_wrap("".join(inner), f"Weekly spare-parts inventory report - {week}")
    return subject, text_body, html_body


def _weekly_pdf_filename(area: dict, now: datetime, used_names: set[str] | None = None) -> str:
    """Build an attachment name from area name and spare type, not database ID."""
    used_names = used_names if used_names is not None else set()
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(area.get("area_name") or "Area")).strip("_")[:45] or "Area"
    spare_type = re.sub(r"[^A-Za-z0-9_-]+", "_", str(area.get("spare_type") or "NORMAL")).strip("_")[:20] or "NORMAL"
    base = f"SMK_SpareParts_Weekly_{safe_name}_{spare_type}_{now:%Y%m%d}"
    filename = f"{base}.pdf"
    duplicate = 2
    while filename.casefold() in {name.casefold() for name in used_names}:
        filename = f"{base}_{duplicate}.pdf"
        duplicate += 1
    used_names.add(filename)
    return filename


def build_weekly_area_pdfs(now: datetime | None = None, *, area_ids: set[int] | None = None) -> list[tuple[str, bytes, str]]:
    """Create one full-inventory PDF for every active area, each with a withdrawal summary."""
    now = now or datetime.now()
    snap = _weekly_snapshot(now) if area_ids is None else _weekly_snapshot(now, area_ids=area_ids)
    result: list[tuple[str, bytes, str]] = []
    used_names: set[str] = set()
    for area in snap["areas"]:
        area_id = int(area["id"])
        area_parts = snap["parts_by_area"].get(area_id, [])
        area_withdrawals = _area_withdrawals(snap, area_id)
        pdf = build_area_weekly_pdf(area, area_parts, area_withdrawals, snap["since"], now)
        filename = _weekly_pdf_filename(area, now, used_names)
        result.append((filename, pdf, "application/pdf"))
    return result


def _alert_text(part: dict, available: int, status: str, *, profile: dict | None = None) -> tuple[str, str, str]:
    # In this database, part_no is the internal Item No.; part_number is the
    # manufacturer/model Part No. operators search for. Show both explicitly.
    item_no = str(part.get("part_no", ""))
    manufacturer_part_no = str(part.get("part_number") or "").strip()
    description = str(part.get("description", ""))
    machine_used = str(part.get("machine_used") or "").strip()
    label = "OUT OF STOCK" if status == "OUT_OF_STOCK" else "NEED TO ORDER"
    subject_kind = "Out of Stock" if status == "OUT_OF_STOCK" else "Need to Order"
    from email_routing import subject as routed_subject
    subject = routed_subject(subject_kind, profile)
    values = [
        ("Part No.", manufacturer_part_no or "Not specified"),
        ("Item No.", item_no or "Not specified"),
        ("Description", description),
        ("Machine used", machine_used or "Not specified"),
        ("Area", str(part.get("area_name", part.get("area", "General")))),
        ("Spare type", str(part.get("effective_spare_type", part.get("spare_type", "NORMAL"))).title()),
        ("Storage bin", str(part.get("location", ""))),
        ("Quantity on hand", str(part.get("qty_on_hand", 0))),
        ("Reserved for active withdrawals", str(part.get("reserved_qty", 0))),
        ("Available quantity", str(available)), ("Order point", str(part.get("order_point_effective", part.get("order_point", part.get("min_qty", 0))))),
        ("Order quantity", str(part.get("order_quantity", 0))), ("Supplier", str(part.get("supplier", "")) or "Not specified"),
    ]
    if status == "LOW_STOCK":
        notice = "A physical stock transaction has been recorded, and this part remains at or below its configured order point. Replenishment is still required."
    else:
        notice = "A physical stock transaction has been recorded, and this part is now out of stock. Immediate replenishment is required."
    lines = [notice, "", *[f"{name}: {value}" for name, value in values]]
    text = f"{label}\n\n" + "\n".join(lines) + "\n\nSMK-PH Spare Parts Inventory"
    rows = "".join(f"<tr><th align='left' style='padding:7px 10px;border-bottom:1px solid #eef1f4;background:#f8fafc'>{html.escape(name)}</th><td style='padding:7px 10px;border-bottom:1px solid #eef1f4'>{html.escape(value)}</td></tr>" for name, value in values)
    logo = _email_logo_html()
    body_html = (f"<div style='font-family:Arial,Helvetica,sans-serif;background:{SMK_PAGE_BG};padding:20px;color:#20354a'>"
                 f"<div style='max-width:720px;margin:auto;background:#fff;border:1px solid {SMK_BORDER};border-radius:10px;overflow:hidden'>"
                 f"<div style='padding:14px 24px;border-bottom:3px solid {SMK_BLUE}'>{logo}</div>"
                 f"<div style='background:{SMK_BLUE};padding:18px 24px;color:#fff;font-size:20px;font-weight:bold'>{html.escape(label)}</div>"
                 f"<div style='padding:22px 24px'><p>{html.escape(notice)}</p>"
                 f"<table style='border-collapse:collapse;width:100%'>{rows}</table>"
                 "<p style='font-size:11px;color:#718096'>Stock availability subtracts quantities reserved for active withdrawals. SMK-PH Spare Parts Inventory.</p></div></div></div>")
    return subject, text, body_html


def _get_or_create_alert_state(part_id: int, initial_status: str = "OK") -> dict:
    """Create a silent baseline for any part first seen by the alert engine.

    A legacy import or a newly-added part must never be treated as a fresh alert
    transition simply because its state row did not exist yet.
    """
    initial_status = str(initial_status or "OK").upper()
    if initial_status not in {"OK", "LOW_STOCK", "OUT_OF_STOCK"}:
        initial_status = "OK"
    with db_cursor() as (_, cur):
        cur.execute("SELECT * FROM stock_alert_state WHERE part_id=%s FOR UPDATE", (part_id,))
        row = cur.fetchone()
        if row is None:
            cur.execute(
                "INSERT IGNORE INTO stock_alert_state (part_id,current_status,last_notified_status,transition_key,last_error) "
                "VALUES (%s,%s,%s,'','')",
                (part_id, initial_status, initial_status),
            )
            cur.execute("SELECT * FROM stock_alert_state WHERE part_id=%s FOR UPDATE", (part_id,))
            row = cur.fetchone()
    if not row:
        raise RuntimeError(f"Could not create stock alert state for part ID {part_id}.")
    return row


def initialize_stock_alert_baseline(*, force: bool = False) -> int:
    """Seed current inventory status without sending stock alerts.

    Called once by the legacy V28 migration and guarded at startup. The state table
    is retained for upgrade compatibility only; stock-status thresholds no longer
    send emails. The weekly report presents current Out-of-Stock/Need-to-Order items.
    """
    marker = "STOCK_ALERT_BASELINE_V28"
    if not force:
        found = fetch_one("SELECT id FROM email_system_log WHERE event=%s LIMIT 1", (marker,))
        if found:
            return 0
    rows = _stock_rows()
    with db_cursor() as (_, cur):
        if not force:
            cur.execute("SELECT id FROM email_system_log WHERE event=%s LIMIT 1 FOR UPDATE", (marker,))
            if cur.fetchone():
                return 0
        for part in rows:
            part_id = int(part["id"])
            status = classify_stock(int(part.get("available_qty") or 0), int(part.get("order_point_effective") or 0))
            cur.execute(
                "INSERT INTO stock_alert_state "
                "(part_id,current_status,last_notified_status,transition_key,last_attempt_at,last_notified_at,last_error,updated_at) "
                "VALUES (%s,%s,%s,'',NULL,NULL,'',NOW()) "
                "ON DUPLICATE KEY UPDATE current_status=VALUES(current_status), "
                "last_notified_status=VALUES(last_notified_status), transition_key='', "
                "last_attempt_at=NULL,last_notified_at=NULL,last_error='',updated_at=NOW()",
                (part_id, status, status),
            )
        cur.execute(
            "INSERT INTO email_system_log (event,result,details) VALUES (%s,'SUCCESS',%s)",
            (marker, f"Baseline initialized for {len(rows)} active part(s). Current migrated inventory is treated as starting state; no alert emails sent."[:1000]),
        )
    return len(rows)


def _update_alert_state(part_id: int, **values) -> None:
    allowed = {"current_status", "last_notified_status", "transition_key", "last_attempt_at", "last_notified_at", "last_error"}
    if not values or any(k not in allowed for k in values):
        raise ValueError("Invalid stock alert state update.")
    assignments = ", ".join(f"`{key}`=%s" for key in values) + ", `updated_at`=NOW()"
    with db_cursor() as (_, cur):
        cur.execute(f"UPDATE stock_alert_state SET {assignments} WHERE part_id=%s", (*values.values(), part_id))


def _transition_email_already_sent(purpose: str, transition_key: str) -> bool:
    row = fetch_one("SELECT id FROM email_send_log WHERE purpose=%s AND request_no=%s AND result='SENT' LIMIT 1", (purpose, transition_key))
    return bool(row)


def _record_stock_alert_mail_log(part: dict, status: str, purpose: str, result: str, details: str,
                                 recipients: list[str] | None = None, cc_recipients: list[str] | None = None,
                                 profile: dict | None = None) -> None:
    """Log skipped/configuration-failed stock alerts in the same table as real email attempts."""
    display_status = "Out of Stock" if status == "OUT_OF_STOCK" else "Need to Order"
    label = "OUT OF STOCK" if status == "OUT_OF_STOCK" else "NEED TO ORDER"
    subject_kind = "Out of Stock" if status == "OUT_OF_STOCK" else "Need to Order"
    from email_routing import subject as routed_subject
    subject = routed_subject(subject_kind, profile)
    to_list = recipients or []
    cc_list = cc_recipients or []
    try:
        with db_cursor() as (_, cur):
            cur.execute(
                "INSERT INTO email_send_log (recipient,subject,result,purpose,request_no,stage,details,to_recipients,cc_recipients,attachment_names) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'')",
                ((to_list[0] if to_list else "")[:254], subject[:998], result[:24], purpose[:40],
                 str(part.get('_transition_key') or '')[:40], status[:24],
                 f"Part No. {part.get('part_number') or 'Not specified'}; Item No. {part.get('part_no', '')} ({display_status}): {details}"[:1000],
                 ", ".join(to_list)[:4000], ", ".join(cc_list)[:4000]),
            )
    except Exception as exc:
        log_mail_system_event("STOCK_ALERT_LOG", "FAILED", f"Could not record {display_status} attempt for {part.get('part_no', '')}: {type(exc).__name__}: {exc}")


def _claim_stock_alert_attempt(part_id: int, status: str, now: datetime, retry_minutes: int, *, force: bool = False) -> bool:
    """Atomically claim one alert attempt so multiple checkers don't send duplicates."""
    sql = (
        "UPDATE stock_alert_state SET last_attempt_at=%s,last_error='' "
        "WHERE part_id=%s AND current_status=%s AND last_notified_status<>%s"
    )
    params: list[object] = [now, int(part_id), status, status]
    if not force:
        sql += " AND (last_attempt_at IS NULL OR last_attempt_at <= %s)"
        params.append(now - timedelta(minutes=retry_minutes))
    with db_cursor() as (_, cur):
        cur.execute(sql, tuple(params))
        return int(cur.rowcount or 0) == 1


def _log_stock_scan_if_due(now: datetime, *, part_count: int, transition_count: int, trigger_reason: str) -> None:
    """Leave a throttled heartbeat in Mail Logs so a stopped checker is diagnosable."""
    try:
        latest = fetch_one(
            "SELECT created_at FROM email_system_log WHERE event='STOCK_ALERT_RETRY' ORDER BY id DESC LIMIT 1"
        )
        last_at = latest.get("created_at") if latest else None
        if last_at and (now - last_at).total_seconds() < 300:
            return
        log_mail_system_event(
            "STOCK_ALERT_RETRY", "SUCCESS",
            f"Evaluated {part_count} pending alert part(s); {transition_count} live transition(s). No catalogue scan was run. Trigger={trigger_reason}.",
        )
    except Exception as exc:
        log_mail_system_event("STOCK_ALERT_RETRY", "FAILED", f"{type(exc).__name__}: {exc}")


def check_stock_alerts(
    *, now: datetime | None = None, force: bool = False, trigger_reason: str = "scheduled",
    part_ids: list[int] | tuple[int, ...] | set[int] | None = None,
    notify_transitions: bool = False,
) -> list[str]:
    """Send threshold alerts only from committed live stock events, plus retry failures.

    When part_ids is omitted, this function does NOT scan the whole catalogue. It only
    retries alerts already queued from a live event. A caller must explicitly set
    notify_transitions=True after an actual physical release or non-zero adjustment.
    Those movements send a new Need to Order reminder even if the part was already
    Need to Order before the movement. Startup baselines and legacy imports only seed
    state and never trigger email; passive jobs cannot create fresh alerts from stock.
    """
    now = now or datetime.now()
    retry_minutes = max(15, min(1440, _env_int("STOCK_ALERT_RETRY_MINUTES", 60)))

    # Scheduled checks only retry known, event-generated pending alerts. This avoids
    # repeatedly scanning migrated stock and generating a new email for every low item.
    if part_ids is None:
        pending = fetch_all(
            "SELECT s.part_id FROM stock_alert_state s JOIN parts p ON p.id=s.part_id "
            "WHERE p.active=1 AND s.current_status IN ('LOW_STOCK','OUT_OF_STOCK') "
            "AND s.current_status<>s.last_notified_status ORDER BY s.updated_at LIMIT 250"
        )
        part_ids = [int(row["part_id"]) for row in pending if row.get("part_id")]
        if not part_ids:
            _log_stock_scan_if_due(now, part_count=0, transition_count=0, trigger_reason=f"{trigger_reason}; pending-only check, no catalogue scan")
            return []

    rows = _stock_rows(part_ids)
    outcomes: list[str] = []
    observed_transitions = 0
    from email_routing import get_profile_for_area, recipients as profile_recipients
    # Categories 2-5 are profile-only. Never fall back to global .env recipient lists.
    profile_mode = True
    for part in rows:
        profile = get_profile_for_area(part.get("area_id"))
        part_id = int(part["id"])
        available = int(part.get("available_qty") or 0)
        status = classify_stock(available, int(part.get("order_point_effective") or 0))
        # If a legacy part has no alert-state row, treat its pre-event state as OK
        # only when this check was explicitly triggered by a committed movement.
        # Passive retry checks use the observed status as a silent baseline.
        initial_state = "OK" if notify_transitions else status
        state = _get_or_create_alert_state(part_id, initial_status=initial_state)
        previous_status = str(state.get("current_status", status) or status).upper()
        last_notified_status = str(state.get("last_notified_status", previous_status) or previous_status).upper()

        # A live physical release or non-zero adjustment is itself an actionable
        # inventory event. If stock was already LOW_STOCK and remains LOW_STOCK,
        # still send a fresh Need to Order reminder so recipients know the item has
        # moved again and has not yet been replenished. A unique transition key makes
        # each committed movement independently idempotent in email_send_log.
        if (
            notify_transitions
            and status == "LOW_STOCK"
            and previous_status == status
            and last_notified_status == status
        ):
            reminder_key = f"P{part_id}-LOW-{now.strftime('%y%m%d%H%M%S%f')}"[:40]
            _update_alert_state(
                part_id, current_status=status, last_notified_status="PENDING",
                transition_key=reminder_key, last_attempt_at=None, last_error="",
            )
            state = {
                **state,
                "current_status": status,
                "last_notified_status": "PENDING",
                "transition_key": reminder_key,
                "last_attempt_at": None,
                "last_error": "",
            }
            last_notified_status = "PENDING"
            log_mail_system_event(
                "STOCK_STATUS_REMINDER", "INFO",
                f"{part.get('part_no')}: live movement left status at Need to Order; available={available}; "
                f"order_point={part.get('order_point_effective')}; trigger={trigger_reason}.",
            )

        if previous_status != status:
            observed_transitions += 1
            if not notify_transitions:
                # Passive checks and non-alert operations reconcile only. They never
                # send a new message for a transition discovered after the fact.
                _update_alert_state(
                    part_id, current_status=status, last_notified_status=status, transition_key="",
                    last_attempt_at=None, last_notified_at=None, last_error="",
                )
                log_mail_system_event(
                    "STOCK_STATUS_BASELINE", "SUCCESS",
                    f"{part.get('part_no')}: {previous_status} -> {status} reconciled without email; trigger={trigger_reason}.",
                )
                continue

            if status == "OK":
                _update_alert_state(
                    part_id, current_status="OK", last_notified_status="OK", transition_key="",
                    last_attempt_at=None, last_notified_at=None, last_error="",
                )
                log_mail_system_event(
                    "STOCK_STATUS_TRANSITION", "SUCCESS",
                    f"{part.get('part_no')}: {previous_status} -> OK; available={available}; order_point={part.get('order_point_effective')}; trigger={trigger_reason}.",
                )
                continue

            transition_key = f"P{part_id}-{status[:3]}-{now.strftime('%y%m%d%H%M%S%f')}"[:40]
            # Keep the last successfully notified status until SMTP succeeds, so this
            # event remains retryable on the small pending queue.
            _update_alert_state(
                part_id, current_status=status, transition_key=transition_key,
                last_attempt_at=None, last_error="",
            )
            log_mail_system_event(
                "STOCK_STATUS_TRANSITION", "INFO",
                f"{part.get('part_no')}: {previous_status} -> {status}; available={available}; order_point={part.get('order_point_effective')}; trigger={trigger_reason}.",
            )
            state = _get_or_create_alert_state(part_id, initial_status=status)
            last_notified_status = str(state.get("last_notified_status", previous_status) or previous_status).upper()

        if status == "OK":
            # Also repair any stale state with an OK live quantity.
            if str(state.get("current_status", "OK")).upper() != "OK" or last_notified_status != "OK":
                _update_alert_state(part_id, current_status="OK", last_notified_status="OK", transition_key="", last_attempt_at=None, last_notified_at=None, last_error="")
            continue
        if last_notified_status == status:
            continue

        purpose = "OUT_OF_STOCK_ALERT" if status == "OUT_OF_STOCK" else "LOW_STOCK_ALERT"
        if not profile:
            details = f"No active email profile is assigned to area_id={part.get('area_id')}; alert is pending and global recipients are disabled because notifications are profile-only."
            if str(state.get("last_error") or "") != details:
                part_for_log = {**part, "_transition_key": state.get("transition_key", "")}
                _record_stock_alert_mail_log(part_for_log, status, purpose, "SKIPPED", details)
                log_mail_system_event("STOCK_ALERT_SEND", "SKIPPED", f"{part.get('part_no')} ({status}); {details}")
                _update_alert_state(part_id, last_error=details)
                outcomes.append(f"SKIPPED: {part.get('part_no')}: {details}")
            continue
        try:
            category = "out_of_stock" if status == "OUT_OF_STOCK" else "low_stock"
            recipients = parse_recipients(profile_recipients(profile, category, "to"))
            cc_recipients = parse_recipients(profile_recipients(profile, category, "cc"))
            env_key = f"email profile {profile.get('profile_name')} {category} To"
        except ValueError as exc:
            details = f"Invalid recipient configuration in {env_key}: {exc}"
            if str(state.get("last_error") or "") != details:
                part_for_log = {**part, "_transition_key": state.get("transition_key", "")}
                _record_stock_alert_mail_log(part_for_log, status, purpose, "FAILED", details, profile=profile)
                log_mail_system_event("STOCK_ALERT_SEND", "FAILED", f"{part.get('part_no')} ({status}); {details}")
                _update_alert_state(part_id, last_error=details)
                outcomes.append(f"FAILED: {part.get('part_no')}: {details}")
            continue
        if not recipients:
            details = f"No To recipients configured in {env_key}; alert is pending and will be sent when recipients are configured."
            if str(state.get("last_error") or "") != details:
                part_for_log = {**part, "_transition_key": state.get("transition_key", "")}
                if profile:
                    _record_stock_alert_mail_log(part_for_log, status, purpose, "SKIPPED", details, recipients, cc_recipients, profile=profile)
                else:
                    _record_stock_alert_mail_log(part_for_log, status, purpose, "SKIPPED", details, recipients, cc_recipients)
                log_mail_system_event("STOCK_ALERT_SEND", "SKIPPED", f"{part.get('part_no')} ({status}); {details}")
                _update_alert_state(part_id, last_error=details)
                outcomes.append(f"SKIPPED: {part.get('part_no')}: {details}")
            continue

        transition_key = str(state.get("transition_key", "") or "")
        if not transition_key:
            transition_key = f"P{part_id}-{status[:3]}-{now.strftime('%y%m%d%H%M%S%f')}"[:40]
            _update_alert_state(part_id, transition_key=transition_key)
            state = _get_or_create_alert_state(part_id, initial_status=status)
        if _transition_email_already_sent(purpose, transition_key):
            _update_alert_state(part_id, last_notified_status=status, last_notified_at=now, last_error="")
            continue
        if not _claim_stock_alert_attempt(part_id, status, now, retry_minutes, force=force):
            continue
        subject, text_body, html_body = _alert_text(part, available, status, profile=profile)
        display_status = "Out of Stock" if status == "OUT_OF_STOCK" else "Need to Order"
        try:
            send_email(recipients, subject, text_body, html_body, cc_addrs=cc_recipients, purpose=purpose, request_no=transition_key, stage=status)
            _update_alert_state(part_id, last_notified_status=status, last_notified_at=now, last_error="")
            log_mail_system_event("STOCK_ALERT_SEND", "SUCCESS", f"{part.get('part_no')} ({display_status}) To={', '.join(recipients)}; CC={', '.join(cc_recipients)}; trigger={trigger_reason}.")
            outcomes.append(f"SENT: {part.get('part_no')} ({display_status}) to {len(recipients)} To recipient(s), {len(cc_recipients)} CC recipient(s)")
        except Exception as exc:
            details = f"{type(exc).__name__}: {exc}"[:1000]
            _update_alert_state(part_id, last_error=details)
            log_mail_system_event("STOCK_ALERT_SEND", "FAILED", f"{part.get('part_no')} ({display_status}); {details}")
            outcomes.append(f"FAILED: {part.get('part_no')} ({display_status}): {details}")

    _log_stock_scan_if_due(now, part_count=len(rows), transition_count=observed_transitions, trigger_reason=trigger_reason)
    return outcomes

def _save_report_log(report_type: str, schedule_key: str, recipient: str, result: str, details: str, *, sent: bool) -> None:
    recipient_hash = hashlib.sha256(recipient.strip().casefold().encode("utf-8")).hexdigest()
    with db_cursor() as (_, cur):
        cur.execute(
            "INSERT INTO scheduled_report_log (report_type,schedule_key,recipient,recipient_hash,result,details,attempted_at,sent_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,NOW(),%s) "
            "ON DUPLICATE KEY UPDATE recipient=VALUES(recipient), result=VALUES(result), details=VALUES(details), "
            "attempted_at=NOW(), sent_at=IF(VALUES(result)='SENT',NOW(),sent_at)",
            (report_type, schedule_key, recipient, recipient_hash, result, details[:1000], datetime.now() if sent else None),
        )


def _report_delivery_row(report_type: str, schedule_key: str, recipient: str) -> dict | None:
    recipient_hash = hashlib.sha256(recipient.strip().casefold().encode("utf-8")).hexdigest()
    return fetch_one("SELECT * FROM scheduled_report_log WHERE report_type=%s AND schedule_key=%s AND recipient_hash=%s LIMIT 1", (report_type, schedule_key, recipient_hash))


def _send_weekly_profile_summaries(now: datetime, *, force: bool = False, profile_id: int | None = None) -> list[str]:
    """Send weekly reports using each active profile's own recipients, areas, weekday, and time."""
    from email_routing import active_profiles_with_areas, recipients as profile_recipients
    try:
        routed_profiles = active_profiles_with_areas()
    except Exception as exc:
        detail = f"Could not load area-based email profiles: {type(exc).__name__}: {exc}"
        log_mail_system_event("WEEKLY_SUMMARY_PROFILE", "FAILED", detail)
        return [f"FAILED: {detail}"]
    if profile_id is not None:
        routed_profiles = [(profile, area_ids) for profile, area_ids in routed_profiles if int(profile.get("id") or 0) == int(profile_id)]
    if not routed_profiles:
        if profile_id is not None:
            return [f"SKIPPED: profile ID {profile_id} is not active or is not assigned to an active area"]
        return ["SKIPPED: no active email profile is assigned to an active area"]

    outcomes: list[str] = []
    retry_minutes = max(15, min(1440, _env_int("WEEKLY_SUMMARY_RETRY_MINUTES", _env_int("STOCK_ALERT_RETRY_MINUTES", 60))))

    for profile, area_ids in routed_profiles:
        current_profile_id = int(profile["id"])
        profile_name = str(profile.get("profile_name") or f"Profile {current_profile_id}")
        from email_routing import weekly_schedule
        profile_day, profile_clock = weekly_schedule(profile)
        if not force and not weekly_summary_is_due(now, profile_day, profile_clock):
            outcomes.append(f"SKIPPED not due: {profile_name} scheduled {profile_day.title()} at {profile_clock}")
            continue
        schedule_key = f"M{now.strftime('%y%m%d%H%M%S')}" if force else _weekly_schedule_key(now, profile_day, profile_clock)
        profile_id = current_profile_id
        report_type = f"WSP{profile_id}"  # unique schedule namespace per profile, even for shared recipients
        try:
            recipients = parse_recipients(profile_recipients(profile, "weekly", "to"))
            cc_recipients = parse_recipients(profile_recipients(profile, "weekly", "cc"))
        except ValueError as exc:
            details = f"Invalid weekly recipients in profile {profile_name!r}: {exc}"
            log_mail_system_event("WEEKLY_SUMMARY_PROFILE", "FAILED", details)
            outcomes.append(f"FAILED: {profile_name}: {details}")
            continue
        if not recipients:
            details = f"No Weekly report To recipients are configured for profile {profile_name!r}."
            log_mail_system_event("WEEKLY_SUMMARY_PROFILE", "SKIPPED", details)
            outcomes.append(f"SKIPPED: {profile_name}: no Weekly report To recipients")
            continue

        pending_to: list[str] = []
        for recipient in recipients:
            prior = _report_delivery_row(report_type, schedule_key, recipient)
            if prior and prior.get("result") == "SENT":
                outcomes.append(f"SKIPPED already sent: {profile_name}: {recipient}")
                continue
            if not force and prior and prior.get("attempted_at") and (now - prior["attempted_at"]).total_seconds() < retry_minutes * 60:
                outcomes.append(f"SKIPPED retry cooldown: {profile_name}: {recipient}")
                continue
            pending_to.append(recipient)
        if not pending_to:
            continue

        try:
            area_id_set = {int(value) for value in area_ids}
            subject, text_body, html_body = build_weekly_summary(
                now, area_ids=area_id_set, profile_name=profile_name
            )
            attachments = build_weekly_area_pdfs(now, area_ids=area_id_set)
        except Exception as exc:
            details = f"Failed to build profile {profile_name!r} report/PDFs: {type(exc).__name__}: {exc}"
            for recipient in pending_to:
                try:
                    _save_report_log(report_type, schedule_key, recipient, "FAILED", details, sent=False)
                except Exception:
                    pass
            log_mail_system_event("WEEKLY_SUMMARY_PROFILE", "FAILED", details)
            outcomes.extend(f"FAILED: {profile_name}: {recipient}: {type(exc).__name__}: {exc}" for recipient in pending_to)
            continue

        attach_names = [item[0] for item in attachments]
        try:
            send_email(
                pending_to, subject, text_body, html_body, cc_addrs=cc_recipients,
                attachments=attachments, purpose="WEEKLY_SUMMARY", request_no=schedule_key,
                stage=f"PROFILE{profile_id}"[:24],
            )
            details = (
                f"Profile={profile_name}; area_ids={sorted(area_id_set)}; SMTP accepted weekly summary. "
                f"To={', '.join(pending_to)}; CC={', '.join(cc_recipients)}; PDFs={', '.join(attach_names)}"
            )
            for recipient in pending_to:
                _save_report_log(report_type, schedule_key, recipient, "SENT", details, sent=True)
                outcomes.append(f"SENT: {profile_name}: {recipient}")
            log_mail_system_event("WEEKLY_SUMMARY_PROFILE", "SUCCESS", details[:950])
        except Exception as exc:
            details = f"Profile={profile_name}; {type(exc).__name__}: {exc}; To={', '.join(pending_to)}; CC={', '.join(cc_recipients)}; PDFs={', '.join(attach_names)}"[:1000]
            for recipient in pending_to:
                try:
                    _save_report_log(report_type, schedule_key, recipient, "FAILED", details, sent=False)
                except Exception:
                    pass
                outcomes.append(f"FAILED: {profile_name}: {recipient}: {type(exc).__name__}: {exc}")
            log_mail_system_event("WEEKLY_SUMMARY_PROFILE", "FAILED", details)
    return outcomes


def send_weekly_summary(*, now: datetime | None = None, force: bool = False, profile_id: int | None = None) -> list[str]:
    """Send weekly reports only through area-based profiles; there is no global recipient fallback."""
    now = now or datetime.now()
    return _send_weekly_profile_summaries(now, force=force, profile_id=profile_id)


def run_scheduled_weekly_summary(*, now: datetime | None = None) -> list[str]:
    """Run only profiles whose own configured weekday/time has arrived."""
    now = now or datetime.now()
    from email_routing import active_profiles_with_areas, weekly_schedule
    try:
        routed_profiles = active_profiles_with_areas()
    except Exception as exc:
        detail = f"Could not load profile-based weekly schedules: {type(exc).__name__}: {exc}"
        log_mail_system_event("WEEKLY_SUMMARY_PROFILE", "FAILED", detail)
        return [f"FAILED: {detail}"]
    outcomes: list[str] = []
    for profile, _area_ids in routed_profiles:
        profile_day, profile_clock = weekly_schedule(profile)
        if weekly_summary_is_due(now, profile_day, profile_clock):
            outcomes.extend(_send_weekly_profile_summaries(now, force=False, profile_id=int(profile["id"])))
    return outcomes


def run_scheduled_stock_alert_retries(*, now: datetime | None = None) -> list[str]:
    """Retry only event-created threshold alerts that are pending; never scan all stock."""
    now = now or datetime.now()
    return check_stock_alerts(now=now, trigger_reason="pending event-alert retry", notify_transitions=False)


def run_scheduled_inventory_emails(*, now: datetime | None = None) -> list[str]:
    """One-shot execution of the weekly report and pending event-alert retries."""
    results = run_scheduled_weekly_summary(now=now)
    results.extend(run_scheduled_stock_alert_retries(now=now))
    return results

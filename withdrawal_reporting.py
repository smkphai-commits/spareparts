"""Fiscal-period and fast-moving-spares calculations for the Reports page.

Fiscal-year numbering is anchored to the user's current fiscal year: FY105 is
April 2026 through March 2027. Period end dates are exclusive for SQL queries.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from math import ceil
from typing import Any, Iterable, Mapping


ANCHOR_FY_NUMBER = 105
ANCHOR_FY_START_YEAR = 2026


def current_fiscal_year_number(day: date | None = None) -> int:
    day = day or date.today()
    start_year = day.year if day.month >= 4 else day.year - 1
    return ANCHOR_FY_NUMBER + (start_year - ANCHOR_FY_START_YEAR)


def fiscal_year_period(fy_number: int) -> tuple[date, date]:
    """Return (inclusive start, exclusive end) for a fiscal year number."""
    start_year = ANCHOR_FY_START_YEAR + (int(fy_number) - ANCHOR_FY_NUMBER)
    return date(start_year, 4, 1), date(start_year + 1, 4, 1)


def fiscal_year_label(fy_number: int) -> str:
    start, end = fiscal_year_period(fy_number)
    return f"FY{int(fy_number)} (Apr {start.year} – Mar {end.year})"


def monthly_period(year: int, month: int) -> tuple[date, date]:
    """Return (inclusive start, exclusive end) for a calendar month."""
    start = date(int(year), int(month), 1)
    if int(month) == 12:
        end = date(int(year) + 1, 1, 1)
    else:
        end = date(int(year), int(month) + 1, 1)
    return start, end


def month_label(year: int, month: int) -> str:
    return date(int(year), int(month), 1).strftime("%B %Y")


def recent_month_periods(today: date | None = None, count: int = 36) -> list[tuple[str, date, date]]:
    """Newest-first monthly periods, including the current month."""
    today = today or date.today()
    index = today.year * 12 + (today.month - 1)
    out: list[tuple[str, date, date]] = []
    for offset in range(max(1, int(count))):
        month_index = index - offset
        year, month_zero = divmod(month_index, 12)
        month = month_zero + 1
        start, end = monthly_period(year, month)
        out.append((month_label(year, month), start, end))
    return out


def build_fast_mover_summary(
    rows: Iterable[Mapping[str, Any]], *, top_fraction: float = 0.25
) -> list[dict[str, Any]]:
    """Aggregate actual ISSUE transactions and label the top quarter by quantity.

    Each row is a stock issue transaction, not just a submitted request. This
    means partial physical releases are counted on the date stock was deducted.
    The default FAST-MOVING group is the top 25% of distinct items by total units
    released in the selected period (at least one item when data exists). Release
    frequency and distinct request count are shown as context.
    """
    grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
    request_sets: dict[tuple[Any, ...], set[str]] = defaultdict(set)
    for row in rows:
        key = (
            row.get("part_id"), str(row.get("item_no") or row.get("part_no") or ""),
            str(row.get("part_number") or ""), str(row.get("description") or ""),
            str(row.get("area") or "General"), str(row.get("spare_type") or "NORMAL").upper(),
        )
        qty = int(row.get("qty_released", row.get("qty", 0)) or 0)
        if key not in grouped:
            grouped[key] = {
                "Item No.": key[1], "Part No./Model No.": key[2] or "—",
                "Description": key[3], "Area": key[4], "Spare Type": key[5].title(),
                "Total Qty Released": 0, "Release Transactions": 0,
                "On-hand Qty (current)": int(row.get("qty_on_hand") or 0),
                "Last Release": row.get("released_at", row.get("created_at")),
            }
        item = grouped[key]
        item["Total Qty Released"] += qty
        item["Release Transactions"] += 1
        item["On-hand Qty (current)"] = int(row.get("qty_on_hand") or 0)
        last_release = row.get("released_at", row.get("created_at"))
        if str(last_release or "") > str(item.get("Last Release") or ""):
            item["Last Release"] = last_release
        req = str(row.get("request_no") or "").strip()
        if req:
            request_sets[key].add(req)

    ordered = sorted(
        grouped.items(),
        key=lambda pair: (
            -int(pair[1]["Total Qty Released"]),
            -int(pair[1]["Release Transactions"]),
            str(pair[1]["Item No."]).casefold(),
        ),
    )
    if not ordered:
        return []
    top_count = max(1, ceil(len(ordered) * min(1.0, max(0.0, float(top_fraction)))))
    out: list[dict[str, Any]] = []
    for rank, (key, value) in enumerate(ordered, start=1):
        row = dict(value)
        row["Rank"] = rank
        row["Distinct Requests"] = len(request_sets.get(key, set()))
        row["Movement Class"] = "FAST-MOVING" if rank <= top_count else "Regular movement"
        out.append(row)
    return out

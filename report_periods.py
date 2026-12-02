"""Fiscal/calendar period helpers for inventory reports.

SMK-PH fiscal years run April 1 through March 31. FY105 therefore maps to
April 2026 through March 2027.
"""
from __future__ import annotations
from datetime import date, datetime


def as_date(value: date | datetime) -> date:
    return value.date() if isinstance(value, datetime) else value


def fiscal_year_number(value: date | datetime) -> int:
    """Return the SMK-PH fiscal-year number (e.g. FY105 for Apr 2026-Mar 2027)."""
    day = as_date(value)
    start_year = day.year if day.month >= 4 else day.year - 1
    return start_year - 1921


def fiscal_year_bounds(fiscal_year: int) -> tuple[datetime, datetime]:
    """Return inclusive start and exclusive end for an FY number."""
    start_year = int(fiscal_year) + 1921
    return datetime(start_year, 4, 1), datetime(start_year + 1, 4, 1)


def calendar_month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    """Return inclusive start and exclusive end for a calendar month."""
    year, month = int(year), int(month)
    if month < 1 or month > 12:
        raise ValueError("month must be between 1 and 12")
    start = datetime(year, month, 1)
    if month == 12:
        end = datetime(year + 1, 1, 1)
    else:
        end = datetime(year, month + 1, 1)
    return start, end


def fiscal_year_label(fiscal_year: int) -> str:
    start_year = int(fiscal_year) + 1921
    return f"FY{int(fiscal_year)} (Apr {start_year}–Mar {start_year + 1})"

"""Strict area-based routing for inventory email notifications.

SMTP credentials and retry intervals remain global in .env. Recipient lists, area
assignments, and weekly weekday/time are stored in MariaDB email profiles. Categories
2–5 never fall back to legacy global recipient or weekly-schedule environment values.
"""
from __future__ import annotations
from datetime import datetime


def list_profiles(*, active_only: bool = False) -> list[dict]:
    from db import fetch_all
    where = "WHERE active=1" if active_only else ""
    return fetch_all(
        "SELECT * FROM email_notification_profiles " + where + " ORDER BY profile_name,id"
    )


def get_profile_for_area(area_id: int | None) -> dict | None:
    from db import fetch_one
    if not area_id:
        return None
    return fetch_one(
        "SELECT ep.* FROM email_area_routes er "
        "JOIN email_notification_profiles ep ON ep.id=er.profile_id "
        "WHERE er.area_id=%s AND ep.active=1 LIMIT 1",
        (int(area_id),),
    )


def get_area_ids_for_profile(profile_id: int) -> list[int]:
    from db import fetch_all
    rows = fetch_all(
        "SELECT er.area_id FROM email_area_routes er "
        "JOIN areas a ON a.id=er.area_id AND a.active=1 "
        "WHERE er.profile_id=%s ORDER BY er.area_id",
        (int(profile_id),),
    )
    return [int(row["area_id"]) for row in rows]


def get_profile_area_map(*, active_profiles_only: bool = True) -> dict[int, dict]:
    from db import fetch_all
    condition = " AND ep.active=1" if active_profiles_only else ""
    rows = fetch_all(
        "SELECT ep.*, er.area_id FROM email_notification_profiles ep "
        "JOIN email_area_routes er ON er.profile_id=ep.id "
        "JOIN areas a ON a.id=er.area_id AND a.active=1 WHERE 1=1" + condition +
        " ORDER BY ep.profile_name, er.area_id"
    )
    result: dict[int, dict] = {}
    for row in rows:
        result[int(row["area_id"])] = row
    return result


def recipients(profile: dict, category: str, copy: str = "to") -> str:
    """Return a raw recipients field, e.g. release_to or weekly_cc."""
    category_map = {
        "release": "release",
        "parts_released": "release",
        "adjustment": "adjustment",
        "stock_adjustment": "adjustment",
        "out_of_stock": "out_of_stock",
        "low_stock": "low_stock",
        "need_to_order": "low_stock",
        "weekly": "weekly",
        "weekly_summary": "weekly",
    }
    prefix = category_map.get(category, category)
    suffix = "cc" if copy.casefold() == "cc" else "to"
    return str(profile.get(f"{prefix}_{suffix}") or "").strip()


def subject(kind: str, profile: dict | None = None, now: datetime | None = None) -> str:
    now = now or datetime.now()
    profile_name = str((profile or {}).get("profile_name") or "").strip()
    middle = f" - {profile_name}" if profile_name else ""
    return f"SMK-PH Spare Parts Monitoring{middle} - {kind} - {now:%Y-%m-%d %H:%M}"


def active_profiles_with_areas() -> list[tuple[dict, list[int]]]:
    profiles = list_profiles(active_only=True)
    result = []
    for profile in profiles:
        area_ids = get_area_ids_for_profile(int(profile["id"]))
        if area_ids:
            result.append((profile, area_ids))
    return result


def weekly_schedule(profile: dict) -> tuple[str, str]:
    """Return validated weekly schedule values stored on a profile."""
    weekdays = {"MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"}
    day = str(profile.get("weekly_day") or "MONDAY").strip().upper()
    if day not in weekdays:
        day = "MONDAY"
    clock = str(profile.get("weekly_time") or "08:00").strip()
    try:
        hour_s, minute_s = clock.split(":", 1)
        hour, minute = int(hour_s), int(minute_s)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
        clock = f"{hour:02d}:{minute:02d}"
    except (ValueError, TypeError):
        clock = "08:00"
    return day, clock

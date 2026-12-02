"""Area-routed Telegram notifications for committed physical parts releases.

This module deliberately does not import telegram_bot, avoiding a circular import
when release_parts() is called from a Telegram button callback. Both web and
Telegram release confirmations reach workflow.release_parts(), so this is the
single notification path for either source.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from typing import Any

from db import fetch_one
from telegram_config import telegram_api_request, token_env_key

LOG = logging.getLogger("telegram_release_notifications")


def _system_event(result: str, details: str) -> None:
    try:
        from mail_service import log_mail_system_event
        log_mail_system_event("TELEGRAM_RELEASE_NOTIFICATION", result, details)
    except Exception:
        LOG.debug("Could not persist Telegram release notification event", exc_info=True)


def _release_request(request_no: str) -> dict[str, Any] | None:
    return fetch_one(
        "SELECT r.*, "
        "COALESCE(p.area_id,(SELECT MIN(a2.id) FROM areas a2 "
        "WHERE a2.active=1 AND a2.area_name=p.area AND a2.spare_type=p.spare_type "
        "HAVING COUNT(*)=1)) AS resolved_area_id, "
        "p.part_no,p.part_number,p.description,p.qty_on_hand,p.order_point,p.min_qty, "
        "(SELECT COALESCE(SUM(active_r.qty_requested-active_r.qty_released),0) "
        " FROM withdrawal_requests active_r WHERE active_r.part_id=p.id "
        " AND active_r.status IN ('PENDING_ENGINEER','APPROVED_AWAITING_RELEASE')) AS reserved_qty, "
        "COALESCE(a.area_name,p.area) AS area_name, "
        "COALESCE(a.spare_type,p.spare_type) AS effective_spare_type, "
        "u.display_name AS requestor_name "
        "FROM withdrawal_requests r JOIN parts p ON p.id=r.part_id "
        "LEFT JOIN areas a ON a.id=p.area_id JOIN users u ON u.id=r.requestor_id "
        "WHERE r.request_no=%s",
        (request_no,),
    )


def _telegram_profile_for_area(area_id: int | None) -> dict[str, Any] | None:
    if not area_id:
        return None
    return fetch_one(
        "SELECT pr.id,pr.profile_name,pr.chat_id "
        "FROM telegram_area_routes tar "
        "JOIN areas a ON a.id=tar.area_id AND a.active=1 "
        "JOIN telegram_approval_profiles pr ON pr.id=tar.profile_id AND pr.active=1 "
        "WHERE tar.area_id=%s LIMIT 1",
        (int(area_id),),
    )


def _build_message(request: dict[str, Any], request_no: str, quantity: int, profile_name: str) -> str:
    now = datetime.now()
    on_hand_after = int(request.get("qty_on_hand") or 0)
    reserved_after = int(request.get("reserved_qty") or 0)
    available_after = on_hand_after - reserved_after
    order_point = int(request.get("order_point") or request.get("min_qty") or 0)
    # Match inventory_notifications.report_stock_status without importing its DB
    # dependency here (this module must remain safe in both app and bot workers).
    if available_after <= 0:
        spare_status = "Out of Stock"
    elif available_after <= order_point:
        spare_status = "Need to Order"
    else:
        spare_status = "OK"
    profile_name = str(profile_name or "").strip()
    profile_part = f" - {profile_name}" if profile_name else ""
    heading = f"SMK-PH Spare Parts Monitoring{profile_part} - Parts Released - {now:%Y-%m-%d %H:%M}"
    details = [
        ("Requestor", str(request.get("requestor_name") or "Not specified").strip()),
        ("Request ID", str(request_no)),
        ("Description", str(request.get("description") or "Not specified").strip()),
        ("Part No.", str(request.get("part_number") or "Not specified").strip()),
        ("Item No.", str(request.get("part_no") or "Not specified").strip()),
        ("Area", str(request.get("area_name") or "General")),
        ("Spare type", str(request.get("effective_spare_type") or "NORMAL").title()),
        ("Requested quantity", str(int(request.get("qty_requested") or 0))),
        ("Quantity released in this transaction", str(int(quantity))),
        ("On-hand quantity after release", str(on_hand_after)),
        ("Reserved for active withdrawals", str(reserved_after)),
        ("Available quantity after reservations", str(available_after)),
        ("Spare status", spare_status),
    ]
    return (
        heading + "\n\nPARTS RELEASED\n\n"
        + "\n".join(f"{name}: {value}" for name, value in details)
        + "\n\nSpare status is calculated from available stock after active withdrawal reservations."
        "\nSMK-PH Spare Parts Inventory"
    )


def send_parts_released_notification(request_no: str, quantity: int) -> bool:
    """Send email-equivalent release details to the Telegram group routed to the item's area.

    Returns True only when Telegram confirms the message was sent. Missing profile/token
    and delivery errors are logged but do not affect the already-committed stock release.
    """
    request = _release_request(str(request_no))
    if not request:
        _system_event("SKIPPED", f"Release {request_no}: request details were not found after commit.")
        return False

    profile = _telegram_profile_for_area(request.get("resolved_area_id"))
    if not profile:
        _system_event(
            "SKIPPED",
            f"Release {request_no}: no active Telegram profile is assigned to area_id={request.get('resolved_area_id')}.",
        )
        return False

    profile_id = int(profile["id"])
    token = os.getenv(token_env_key(profile_id), "").strip()
    chat_id = str(profile.get("chat_id") or "").strip()
    if not token or not chat_id:
        _system_event(
            "FAILED",
            f"Release {request_no}: Telegram profile {profile.get('profile_name')!r} has no token or group chat ID.",
        )
        return False

    message = _build_message(request, str(request_no), int(quantity), str(profile.get("profile_name") or ""))
    # Telegram's sendMessage limit is 4096 characters. Keep the key inventory rows and
    # avoid API rejection when a user-entered description/reason is unusually long.
    if len(message) > 4000:
        message = message[:3980].rstrip() + "\n\n[Message shortened]"

    attempts = 3
    for attempt in range(1, attempts + 1):
        try:
            telegram_api_request(
                token,
                "sendMessage",
                {"chat_id": chat_id, "text": message, "disable_web_page_preview": True},
            )
            _system_event(
                "SUCCESS",
                f"Parts-release Telegram notification sent for {request_no} to profile {profile.get('profile_name')!r}, chat_id={chat_id}, qty={int(quantity)}.",
            )
            return True
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            lowered = error.casefold()
            transient = any(tag in lowered for tag in (
                "cannot connect", "timed out", "timeout", "connection reset",
                "connection aborted", "winerror 10060", "winerror 10054",
                "winerror 10051", "http 429", "http 500", "http 502",
                "http 503", "http 504", "temporarily unavailable",
            ))
            if transient and attempt < attempts:
                delay = 2 ** attempt
                LOG.warning(
                    "Telegram release notification attempt %s/%s failed for %s; retrying in %ss: %s",
                    attempt, attempts, request_no, delay, error,
                )
                time.sleep(delay)
                continue
            _system_event(
                "FAILED",
                f"Release {request_no}: Telegram sendMessage failed for profile {profile.get('profile_name')!r} "
                f"(attempt {attempt}/{attempts}): {error}"[:950],
            )
            LOG.error("Telegram release notification failed for %s: %s", request_no, error)
            return False
    return False


def send_parts_released_notification_async(request_no: str, quantity: int) -> None:
    """Run the release notification off-thread so Telegram latency never delays stock release."""
    import threading

    def _run() -> None:
        try:
            send_parts_released_notification(str(request_no), int(quantity))
        except Exception as exc:
            _system_event("FAILED", f"Unexpected release notification error for {request_no}: {type(exc).__name__}: {exc}"[:950])
            LOG.exception("Unexpected Telegram release notification failure for %s", request_no)

    try:
        threading.Thread(
            target=_run,
            name=f"telegram-release-{str(request_no)[:22]}",
            daemon=True,
        ).start()
    except Exception as exc:
        _system_event("FAILED", f"Could not start release notification for {request_no}: {type(exc).__name__}: {exc}"[:950])

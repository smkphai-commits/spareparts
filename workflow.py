from __future__ import annotations
from datetime import datetime
from html import escape
import os
import re
import secrets
import threading
import unicodedata

import pymysql
from db import connect, available_qty, write_audit, fetch_one, fetch_all, db_cursor
from mail_service import send_email, log_mail_system_event
from door_controller import command_door, door_config_status



def _trigger_stock_alert_check_async(reason: str, *, part_id: int, notify_transitions: bool = False) -> None:
    """Evaluate the affected part after a committed physical stock movement; never scan the catalogue."""
    def _run() -> None:
        try:
            from inventory_notifications import check_stock_alerts
            outcomes = check_stock_alerts(
                part_ids=[int(part_id)],
                notify_transitions=notify_transitions,
                trigger_reason=f"workflow:{reason}",
            )
            if outcomes:
                log_mail_system_event("STOCK_ALERT_TRIGGER", "INFO", f"Triggered by {reason}; " + " | ".join(outcomes)[:850])
            else:
                log_mail_system_event("STOCK_ALERT_TRIGGER", "SUCCESS", f"Checked threshold status after {reason}; no new unsent threshold transition was due.")
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"[:900]
            log_mail_system_event("STOCK_ALERT_TRIGGER", "FAILED", f"Trigger={reason}; {detail}")
    try:
        thread = threading.Thread(target=_run, name=f"stock-alert-{str(reason)[:24]}", daemon=True)
        thread.start()
    except Exception as exc:
        log_mail_system_event("STOCK_ALERT_TRIGGER", "FAILED", f"Could not start threshold check after {reason}: {type(exc).__name__}: {exc}")


def _seed_stock_alert_state_in_cursor(cur, part_id: int, available_qty: int, order_point: int) -> None:
    """Store a silent baseline for create/edit/receipt actions that must not email."""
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


def new_request_no() -> str:
    """Generate a unique-looking withdrawal request ID in the established SPR format.

    Format: SPR-YYYYMMDD-XXXXXXXX. The random suffix avoids exposing database
    sequence details and is compatible with the request_no column and older
    request-ID parsers. The database UNIQUE constraint remains the final guard
    against duplicates.
    """
    return f"SPR-{datetime.now():%Y%m%d}-{secrets.token_hex(4).upper()}"


def create_withdrawal_request(*, requestor_id: int, part_id: int, quantity: int, machine_no: str, reason: str, work_order: str) -> tuple[str, str | None]:
    if quantity < 1:
        raise ValueError("Requested quantity must be at least 1.")
    if not machine_no.strip() or not reason.strip():
        raise ValueError("Machine/equipment number and withdrawal reason are required.")

    request_no = new_request_no()
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, description, active FROM parts WHERE id=%s FOR UPDATE", (part_id,))
            part = cur.fetchone()
            if not part or not part["active"]:
                raise ValueError("The selected part is not active.")
            avail = available_qty(cur, part_id)
            if quantity > avail:
                raise ValueError(f"Requested quantity ({quantity}) exceeds available stock ({avail}).")
            cur.execute(
                "INSERT INTO withdrawal_requests (request_no, requestor_id, part_id, qty_requested, machine_no, reason, work_order, status) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,'PENDING_ENGINEER')",
                (request_no, requestor_id, part_id, quantity, machine_no.strip(), reason.strip(), work_order.strip()),
            )
            request_id = cur.lastrowid
            write_audit(cur, "WITHDRAWAL_SUBMITTED", f"Part ID={part_id}; quantity={quantity}; machine={machine_no.strip()}", actor_user_id=requestor_id, request_id=request_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return request_no, None


def decide_engineer_withdrawal_request(
    *, request_no: str, decision: str, actor_user_id: int, rejection_reason: str = "",
    return_door_result: bool = False, actor_context: str = ""
) -> str | tuple[str, dict | None]:
    """Apply an engineer decision from the in-app backup page.

    The state transition and audit record are committed locally in one transaction.
    Withdrawal approvals are performed only in the application or configured Telegram group; email approval is disabled.
    The default audit source remains source=IN_APP_BACKUP when actor_context is omitted.
    """
    decision = str(decision or "").strip().upper()
    if decision not in ("APPROVE", "REJECT"):
        raise ValueError("Decision must be APPROVE or REJECT.")

    conn = connect()
    resulting_status = ""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, username, display_name, email, role, active FROM users WHERE id=%s", (int(actor_user_id),))
            actor = cur.fetchone()
            if not actor or not int(actor.get("active") or 0):
                raise PermissionError("Your account is inactive. Sign in with an active Machine Engineer account.")
            actor_role = str(actor.get("role") or "").upper()
            if actor_role not in ("ENGINEER", "ADMIN"):
                raise PermissionError("Only an active Engineer or Admin account can approve or reject withdrawal requests.")
            actor_email = str(actor.get("email") or "").strip()
            actor_label = actor_context or actor_email or str(actor.get("username") or actor.get("display_name") or f"user:{actor_user_id}")

            cur.execute(
                "SELECT r.id, r.request_no, r.requestor_id, r.part_id, r.status "
                "FROM withdrawal_requests r JOIN users req ON req.id=r.requestor_id "
                "WHERE r.request_no=%s FOR UPDATE",
                (request_no,),
            )
            request = cur.fetchone()
            if not request:
                raise ValueError("Withdrawal request was not found.")
            if str(request.get("status") or "").upper() != "PENDING_ENGINEER":
                raise ValueError(
                    f"This request has already been handled (current status: {request.get('status')}). "
                    "Refresh the page to see the latest status."
                )
            if int(request.get("requestor_id") or 0) == int(actor_user_id) and not str(actor_context).startswith("TELEGRAM_GROUP"):
                raise PermissionError("The requestor cannot approve or reject their own withdrawal request.")

            if decision == "APPROVE":
                cur.execute(
                    "UPDATE withdrawal_requests SET status='APPROVED_AWAITING_RELEASE', "
                    "engineer_approved_by=%s, engineer_approved_at=NOW(), updated_at=NOW() "
                    "WHERE id=%s AND status='PENDING_ENGINEER'",
                    (actor_label, int(request["id"])),
                )
                resulting_status = "APPROVED_AWAITING_RELEASE"
                if cur.rowcount != 1:
                    raise ValueError("Another decision was recorded first. Refresh the page and check the current status.")
                if door_config_status().get("configured"):
                    cur.execute("UPDATE withdrawal_requests SET door_unlock_at=COALESCE(door_unlock_at,NOW()) WHERE id=%s", (int(request["id"]),))
                write_audit(
                    cur, "ENGINEER_APPROVED",
                    f"Request={request_no}; source={actor_context or 'IN_APP_BACKUP'}; actor_role={actor_role}; actor_username={actor.get('username')}; awaiting physical stock release",
                    actor_user_id=int(actor_user_id), actor_email=(actor_context[:254] if actor_context else actor_email), request_id=int(request["id"]),
                )
            else:
                reason = str(rejection_reason or "").strip() or "No reason provided by Engineer"
                cur.execute(
                    "UPDATE withdrawal_requests SET status='REJECTED', rejected_stage='ENGINEER', "
                    "rejected_by=%s, rejected_at=NOW(), rejection_reason=%s, updated_at=NOW() "
                    "WHERE id=%s AND status='PENDING_ENGINEER'",
                    (actor_label, reason, int(request["id"])),
                )
                resulting_status = "REJECTED"
                if cur.rowcount != 1:
                    raise ValueError("Another decision was recorded first. Refresh the page and check the current status.")
                write_audit(
                    cur, "ENGINEER_REJECTED",
                    f"Request={request_no}; source={actor_context or 'IN_APP_BACKUP'}; actor_role={actor_role}; actor_username={actor.get('username')}; reason={reason}",
                    actor_user_id=int(actor_user_id), actor_email=(actor_context[:254] if actor_context else actor_email), request_id=int(request["id"]),
                )

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    door_result = None
    if decision == "APPROVE":
        # The database decision is committed first. A failed hardware command does not
        # roll back the approval; the application reports the door-control failure.
        door_result = command_door(
            "unlock", request_no=request_no, actor_user_id=actor_user_id,
            source="IN_APP_ENGINEER_APPROVAL",
        )
    if return_door_result:
        return resulting_status, door_result
    return resulting_status


def confirm_parts_received(*, request_no: str, actor_user_id: int) -> dict:
    """Complete a released withdrawal when its original requestor confirms receipt.

    Receipt confirmation is the final workflow action: status changes from RELEASED
    to COMPLETED and the Arduino LOCK command is dispatched immediately in a background
    thread. The only concurrency exception is a newer Engineer approval recorded after
    the confirmation, whose unlock must not be overridden by a stale lock command.
    Any active account may confirm only its own request; the role need not be REQUESTOR
    because Admin/Engineer/PIC accounts may also be the original requestor.
    """
    conn = connect()
    remaining_door_requests = 0
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, role, active FROM users WHERE id=%s", (int(actor_user_id),))
            actor = cur.fetchone()
            if not actor or not int(actor.get("active") or 0):
                raise PermissionError("Your account is inactive.")

            cur.execute(
                "SELECT id, requestor_id, status, requestor_confirmed_at, qty_requested, qty_released, door_unlock_at "
                "FROM withdrawal_requests WHERE request_no=%s FOR UPDATE", (request_no,)
            )
            request = cur.fetchone()
            if not request:
                raise ValueError("Withdrawal request was not found.")
            if int(request["requestor_id"]) != int(actor_user_id):
                raise PermissionError("You can only confirm a request that you submitted.")
            if request.get("requestor_confirmed_at") is not None or str(request.get("status") or "").upper() == "COMPLETED":
                raise ValueError("Receipt for this request has already been confirmed.")
            if str(request.get("status") or "").upper() != "RELEASED":
                raise ValueError("You can confirm receipt only after the PIC records the full physical release.")
            if int(request.get("qty_released") or 0) < int(request.get("qty_requested") or 0):
                raise ValueError("The full requested quantity has not been recorded as released yet.")

            cur.execute(
                "UPDATE withdrawal_requests SET status='COMPLETED', requestor_confirmed_by=%s, "
                "requestor_confirmed_at=NOW(), updated_at=NOW() "
                "WHERE id=%s AND status='RELEASED' AND requestor_confirmed_at IS NULL",
                (int(actor_user_id), int(request["id"])),
            )
            if cur.rowcount != 1:
                raise ValueError("Receipt confirmation was recorded by another action. Refresh the page.")
            write_audit(
                cur, "WITHDRAWAL_COMPLETED",
                f"Request={request_no}; original requestor confirmed the full physical release; final_status=COMPLETED",
                actor_user_id=int(actor_user_id), request_id=int(request["id"]),
            )

            # Do not require door_unlock_at on legacy rows; this was the reason some
            # already-released requests could not reach the lock step in the old UI.
            # Count unfinished requests for diagnostics, but do not delay this relock.
            cfg = door_config_status()
            door_managed_request = bool(request.get("door_unlock_at") is not None or cfg.get("configured"))
            if door_managed_request:
                cur.execute(
                    "SELECT COUNT(*) AS n FROM withdrawal_requests "
                    "WHERE status='APPROVED_AWAITING_RELEASE' "
                    "OR (status='RELEASED' AND requestor_confirmed_at IS NULL)"
                )
                remaining_door_requests = int((cur.fetchone() or {}).get("n") or 0)
            else:
                remaining_door_requests = 0
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    door_cfg = door_config_status()
    door_managed_request = bool(request.get("door_unlock_at") is not None or door_cfg.get("configured"))
    # The requestor confirmation itself is the lock trigger. The remaining count is
    # reported for diagnostics, but must not delay the lock command after this action.
    door_lock_sent = bool(door_managed_request)
    door_lock_queued = False
    door_result = None
    if door_lock_sent:
        # Receipt and COMPLETED status are committed first. Dispatch the explicit LOCK
        # command immediately without making the requestor wait on the LAN timeout.
        if door_cfg.get("enabled") and door_cfg.get("configured"):
            try:
                worker = threading.Thread(
                    target=_send_receipt_lock_command,
                    kwargs={"request_no": request_no, "actor_user_id": int(actor_user_id)},
                    name=f"door-lock-{request_no}",
                    daemon=True,
                )
                worker.start()
                door_lock_queued = True
            except Exception:
                door_result = command_door(
                    "lock", request_no=request_no, actor_user_id=actor_user_id,
                    source="REQUESTOR_RECEIPT_CONFIRMATION",
                )
        else:
            door_result = command_door(
                "lock", request_no=request_no, actor_user_id=actor_user_id,
                source="REQUESTOR_RECEIPT_CONFIRMATION",
            )
    return {
        "request_no": request_no,
        "door_managed_request": door_managed_request,
        "remaining_door_requests": remaining_door_requests,
        "door_lock_sent": door_lock_sent,
        "door_lock_queued": door_lock_queued,
        "door_result": door_result,
        "completed": True,
    }


def _send_receipt_lock_command(*, request_no: str, actor_user_id: int) -> None:
    """Send final relay-HIGH command off the UI path after receipt completion."""
    try:
        # Avoid a stale lock overriding a newer approval/unlock that was recorded after
        # this confirmation. Older open requests do not delay the requested relock.
        active = fetch_one(
            "SELECT COUNT(*) AS n FROM withdrawal_requests active "
            "JOIN withdrawal_requests completed ON completed.request_no=%s "
            "WHERE active.id<>completed.id AND active.status='APPROVED_AWAITING_RELEASE' "
            "AND active.door_unlock_at IS NOT NULL "
            "AND active.engineer_approved_at > completed.requestor_confirmed_at"
            , (request_no,)
        ) or {"n": 0}
        if int(active.get("n") or 0) > 0:
            from door_controller import _append_log
            _append_log(
                "lock", False,
                "A newer Engineer approval was recorded after this receipt confirmation; the lock was skipped to avoid overriding the newer unlock.",
                request_no, "REQUESTOR_RECEIPT_CONFIRMATION",
            )
            return
        command_door(
            "lock", request_no=request_no, actor_user_id=actor_user_id,
            source="REQUESTOR_RECEIPT_CONFIRMATION",
        )
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Unexpected background Arduino lock error for request %s", request_no
        )


def release_parts(*, request_no: str, quantity: int, actor_user_id: int, reference_no: str, notes: str = "", actor_context: str = "") -> str:
    if quantity < 1:
        raise ValueError("Release quantity must be at least 1.")
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM withdrawal_requests WHERE request_no=%s FOR UPDATE", (request_no,))
            request = cur.fetchone()
            if not request:
                raise ValueError("Request not found.")
            if request["status"] != "APPROVED_AWAITING_RELEASE":
                raise ValueError("Only fully approved requests can be released.")
            remaining = int(request["qty_requested"]) - int(request["qty_released"])
            if quantity > remaining:
                raise ValueError(f"Cannot release {quantity}; approved quantity remaining is {remaining}.")
            cur.execute("SELECT qty_on_hand, part_no FROM parts WHERE id=%s FOR UPDATE", (request["part_id"],))
            part = cur.fetchone()
            if not part or int(part["qty_on_hand"]) < quantity:
                raise ValueError("Current on-hand stock is insufficient; release was not recorded.")
            cur.execute("UPDATE parts SET qty_on_hand=qty_on_hand-%s, updated_at=NOW() WHERE id=%s", (quantity, request["part_id"]))
            qty_released = int(request["qty_released"]) + quantity
            new_status = "RELEASED" if qty_released >= int(request["qty_requested"]) else "APPROVED_AWAITING_RELEASE"
            cur.execute("UPDATE withdrawal_requests SET qty_released=%s, status=%s, updated_at=NOW() WHERE id=%s", (qty_released, new_status, request["id"]))
            cur.execute(
                "INSERT INTO stock_transactions (part_id, request_id, movement_type, qty, reference_no, actor_user_id, notes) "
                "VALUES (%s,%s,'ISSUE',%s,%s,%s,%s)",
                (request["part_id"], request["id"], quantity, reference_no.strip() or request_no, actor_user_id, notes.strip()),
            )
            write_audit(cur, "PARTS_RELEASED", f"Request={request_no}; part={part['part_no']}; qty={quantity}; total_released={qty_released}; status={new_status}; source={actor_context or 'WEB'}", actor_user_id=actor_user_id, actor_email=(actor_context[:254] if actor_context else ""), request_id=request["id"])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    # Kick off the separate threshold check immediately after commit so it is not
    # delayed by the independent Parts Released email's SMTP latency.
    _trigger_stock_alert_check_async(f"physical release {request_no}", part_id=int(request["part_id"]), notify_transitions=True)
    # The same release_parts() workflow is used by the web UI and Telegram callbacks.
    # Notify the area-routed Telegram group after the stock transaction is committed,
    # independently of SMTP delivery and without delaying the release action.
    try:
        from telegram_release_notifications import send_parts_released_notification_async
        send_parts_released_notification_async(request_no, quantity)
    except Exception as exc:
        log_mail_system_event(
            "TELEGRAM_RELEASE_NOTIFICATION", "FAILED",
            f"Could not queue Telegram release notification for {request_no}: {type(exc).__name__}: {exc}"[:950],
        )
    _notify_requestor_after_release(request_no, quantity, new_status)
    return new_status


def _notify_stock_adjustment(
    part_id: int, old_qty: int, new_qty: int, delta: int, actor_user_id: int,
    reference_no: str, notes: str,
) -> None:
    """Email an actual non-zero stock adjustment; never email mere stock-status transitions."""
    try:
        from inventory_notifications import parse_recipients
        from email_routing import get_profile_for_area, recipients as profile_recipients, subject as profile_subject
        part = fetch_one(
            "SELECT p.area_id AS area_id, p.part_no, p.part_number, p.description, p.area, p.spare_type, p.location, "
            "a.area_name AS area_master_name, a.spare_type AS area_master_spare_type, "
            "u.display_name AS actor_name FROM parts p "
            "LEFT JOIN areas a ON a.id=p.area_id LEFT JOIN users u ON u.id=%s WHERE p.id=%s",
            (int(actor_user_id), int(part_id)),
        )
        if not part:
            raise RuntimeError(f"Part {part_id} was not found after the stock adjustment committed.")
        profile = get_profile_for_area(part.get("area_id"))
        if not profile:
            log_mail_system_event(
                "STOCK_ADJUSTMENT_NOTIFICATION", "SKIPPED",
                f"Adjustment committed for {part.get('part_no')}, but no active email profile is assigned to area_id={part.get('area_id')}; global recipients are disabled.",
            )
            return
        to_recipients = parse_recipients(profile_recipients(profile, "adjustment", "to"))
        cc_recipients = parse_recipients(profile_recipients(profile, "adjustment", "cc"))
        if not to_recipients:
            log_mail_system_event(
                "STOCK_ADJUSTMENT_NOTIFICATION", "SKIPPED",
                f"Adjustment committed for part_id={part_id}, delta={delta}, but no stock-adjustment To recipients are configured for its route.",
            )
            return
        when = datetime.now()
        subject = profile_subject("Stock Adjustment", profile, when)
        direction = "increased" if delta > 0 else "decreased"
        movement = f"{abs(delta)} unit(s) {direction}"
        details = [
            ("Movement", "Stock Adjustment"),
            ("Area", str(part.get("area_master_name") or part.get("area") or "General")),
            ("Spare type", str(part.get("area_master_spare_type") or part.get("spare_type") or "NORMAL").title()),
            ("Item No.", str(part.get("part_no") or "Not specified")),
            ("Part No.", str(part.get("part_number") or "Not specified")),
            ("Description", str(part.get("description") or "")),
            ("Stock adjustment", movement),
            ("Previous on-hand quantity", str(old_qty)),
            ("New on-hand quantity", str(new_qty)),
            ("Quantity change", f"{delta:+d}"),
            ("Reference", str(reference_no or "PHYSICAL-STOCKTAKE")),
            ("Adjusted by", str(part.get("actor_name") or f"User ID {actor_user_id}")),
            ("Notes", str(notes or "")),
            ("Timestamp", when.strftime("%Y-%m-%d %H:%M:%S")),
        ]
        text_body = "SMK-PH STOCK ADJUSTMENT\n\n" + "\n".join(f"{k}: {v}" for k, v in details) + "\n\nSMK-PH Spare Parts Inventory"
        html_rows = "".join(
            f"<tr><th align='left' style='padding:7px;border-bottom:1px solid #e4e7eb;background:#f8fafc'>{escape(k)}</th>"
            f"<td style='padding:7px;border-bottom:1px solid #e4e7eb'>{escape(v)}</td></tr>"
            for k, v in details
        )
        html_body = (
            "<div style='font-family:Arial,Helvetica,sans-serif;color:#20354a;max-width:760px;margin:auto'>"
            "<h2 style='color:#387DCE'>Stock adjustment recorded</h2>"
            "<p>An actual physical stock adjustment has been committed in SMK-PH Spare Parts Monitoring.</p>"
            f"<table style='width:100%;border-collapse:collapse'>{html_rows}</table>"
            "<p style='color:#718096;font-size:12px'>SMK-PH Spare Parts Inventory</p></div>"
        )
        send_email(
            to_recipients, subject, text_body, html_body,
            cc_addrs=cc_recipients, purpose="STOCK_ADJUSTMENT", request_no=str(reference_no or "PHYSICAL-STOCKTAKE"),
            stage="ADJUSTMENT",
        )
        log_mail_system_event(
            "STOCK_ADJUSTMENT_NOTIFICATION", "SUCCESS",
            f"Adjustment email sent for {part.get('part_no')}: {old_qty} -> {new_qty} (delta {delta:+d}); To={', '.join(to_recipients)}; CC={', '.join(cc_recipients)}.",
        )
    except Exception as exc:
        log_mail_system_event(
            "STOCK_ADJUSTMENT_NOTIFICATION", "FAILED",
            f"Adjustment for part_id={part_id}, delta={delta}: {type(exc).__name__}: {exc}"[:950],
        )


def _notify_requestor_after_release(request_no: str, quantity: int, status: str) -> None:
    """Send a branded parts-release notice using the same table layout as stock alerts."""
    request = fetch_one(
        "SELECT r.*, p.area_id AS mail_area_id, p.part_no, p.part_number, p.description, p.qty_on_hand, p.order_point, p.min_qty, "
        "(SELECT COALESCE(SUM(active_r.qty_requested-active_r.qty_released),0) "
        " FROM withdrawal_requests active_r WHERE active_r.part_id=p.id "
        " AND active_r.status IN ('PENDING_ENGINEER','APPROVED_AWAITING_RELEASE')) AS reserved_qty, "
        "COALESCE(a.area_name,p.area) AS area_name, "
        "COALESCE(a.spare_type,p.spare_type) AS effective_spare_type, "
        "u.email AS requestor_email, u.display_name AS requestor_name "
        "FROM withdrawal_requests r JOIN parts p ON p.id=r.part_id "
        "LEFT JOIN areas a ON a.id=p.area_id JOIN users u ON u.id=r.requestor_id "
        "WHERE r.request_no=%s",
        (request_no,),
    )
    if not request:
        return

    recipients: set[str] = set()
    requestor_email = str(request.get("requestor_email") or "").strip()
    profile = None
    try:
        from inventory_notifications import (
            parse_recipients, report_stock_status, _email_logo_html,
            SMK_PAGE_BG, SMK_BORDER, SMK_BLUE,
        )
        from email_routing import get_profile_for_area, recipients as profile_recipients, subject as profile_subject
        profile = get_profile_for_area(request.get("mail_area_id"))
        if not profile:
            log_mail_system_event(
                "RELEASE_NOTIFICATION", "SKIPPED",
                f"No active email profile is assigned to area_id={request.get('mail_area_id')} for {request_no}; profile-only routing is enforced.",
            )
            return
        recipients.update(
            address for address in parse_recipients(profile_recipients(profile, "release", "to"))
            if not address.lower().endswith((".local", ".example"))
        )
        # The requestor's own address remains an additional dynamic recipient, but it is
        # included only for an area that has an active release-notification profile.
        if requestor_email and not requestor_email.lower().endswith((".local", ".example")):
            recipients.add(requestor_email)
        cc_recipients = [
            address for address in parse_recipients(profile_recipients(profile, "release", "cc"))
            if not address.lower().endswith((".local", ".example"))
        ]
        cc_recipients = list({address.casefold(): address for address in cc_recipients}.values())
    except ValueError as exc:
        log_mail_system_event("RELEASE_NOTIFICATION_CONFIG", "FAILED", str(exc))
        cc_recipients = []
        from inventory_notifications import report_stock_status, _email_logo_html, SMK_PAGE_BG, SMK_BORDER, SMK_BLUE
    if not recipients:
        log_mail_system_event("RELEASE_NOTIFICATION", "SKIPPED", f"No deliverable profile or requestor recipient configured for {request_no}.")
        return

    subject = profile_subject("Parts Released", profile)
    area_name = str(request.get("area_name") or "General")
    spare_type = str(request.get("effective_spare_type") or "NORMAL").title()
    on_hand_after = int(request.get("qty_on_hand") or 0)
    reserved_after = int(request.get("reserved_qty") or 0)
    available_after = on_hand_after - reserved_after
    order_point = int(request.get("order_point") or request.get("min_qty") or 0)
    spare_status = report_stock_status(available_after, order_point)
    manufacturer_part_no = str(request.get("part_number") or "Not specified").strip()
    item_no = str(request.get("part_no") or "Not specified").strip()
    description = str(request.get("description") or "Not specified").strip()
    requestor_name = str(request.get("requestor_name") or "Not specified").strip()
    requested_qty = int(request.get("qty_requested") or 0)
    status_colors = {"OK": "#237A3B", "Need to Order": "#8A6D00", "Out of Stock": "#C62828"}
    details = [
        ("Requestor", requestor_name),
        ("Request ID", str(request_no)),
        ("Description", description),
        ("Part No.", manufacturer_part_no),
        ("Item No.", item_no),
        ("Area", area_name),
        ("Spare type", spare_type),
        ("Requested quantity", str(requested_qty)),
        ("Quantity released in this transaction", str(int(quantity))),
        ("On-hand quantity after release", str(on_hand_after)),
        ("Reserved for active withdrawals", str(reserved_after)),
        ("Available quantity after reservations", str(available_after)),
        ("Spare status", spare_status),
    ]
    text = (
        "PARTS RELEASED\n\n"
        + "\n".join(f"{name}: {value}" for name, value in details)
        + "\n\nSMK-PH Spare Parts Inventory"
    )
    html_row_parts = []
    for name, value in details:
        value_style = f"color:{status_colors[spare_status]};font-weight:700;" if name == "Spare status" else ""
        html_row_parts.append(
            f"<tr><th align='left' style='padding:7px 10px;border-bottom:1px solid #eef1f4;background:#f8fafc'>{escape(name)}</th>"
            f"<td style='padding:7px 10px;border-bottom:1px solid #eef1f4;{value_style}'>{escape(value)}</td></tr>"
        )
    html_rows = "".join(html_row_parts)
    logo = _email_logo_html()
    html_body = (
        f"<div style='font-family:Arial,Helvetica,sans-serif;background:{SMK_PAGE_BG};padding:20px;color:#20354a'>"
        f"<div style='max-width:720px;margin:auto;background:#fff;border:1px solid {SMK_BORDER};border-radius:10px;overflow:hidden'>"
        f"<div style='padding:14px 24px;border-bottom:3px solid {SMK_BLUE}'>{logo}</div>"
        f"<div style='background:{SMK_BLUE};padding:18px 24px;color:#fff;font-size:20px;font-weight:bold'>PARTS RELEASED</div>"
        "<div style='padding:22px 24px'><p>A physical parts release has been recorded. The details below show the stock position after this release.</p>"
        f"<table style='border-collapse:collapse;width:100%'>{html_rows}</table>"
        "<p style='font-size:11px;color:#718096'>Spare status is calculated from available stock after active withdrawal reservations. SMK-PH Spare Parts Inventory.</p>"
        "</div></div></div>"
    )
    try:
        send_email(
            sorted(recipients, key=str.casefold), subject, text, html_body,
            cc_addrs=cc_recipients, purpose="RELEASE_NOTIFICATION", request_no=request_no, stage="RELEASE",
        )
    except Exception as exc:
        log_mail_system_event("RELEASE_NOTIFICATION", "FAILED", f"{request_no}: {type(exc).__name__}: {exc}")



def receive_stock(*, part_id: int, quantity: int, actor_user_id: int, reference_no: str, notes: str = "") -> None:
    if quantity < 1:
        raise ValueError("Receipt quantity must be at least 1.")
    with db_cursor() as (_, cur):
        cur.execute("SELECT part_no, qty_on_hand, order_point, min_qty FROM parts WHERE id=%s FOR UPDATE", (part_id,))
        part = cur.fetchone()
        if not part:
            raise ValueError("Part not found.")
        new_on_hand = int(part.get("qty_on_hand") or 0) + int(quantity)
        cur.execute("UPDATE parts SET qty_on_hand=%s, updated_at=NOW() WHERE id=%s", (new_on_hand, part_id))
        cur.execute("INSERT INTO stock_transactions (part_id, movement_type, qty, reference_no, actor_user_id, notes) VALUES (%s,'RECEIPT',%s,%s,%s,%s)",
                    (part_id, quantity, reference_no.strip(), actor_user_id, notes.strip()))
        cur.execute("SELECT COALESCE(SUM(qty_requested-qty_released),0) AS reserved_qty FROM withdrawal_requests WHERE part_id=%s AND status IN ('PENDING_ENGINEER','APPROVED_AWAITING_RELEASE')", (part_id,))
        reserved = int((cur.fetchone() or {}).get("reserved_qty") or 0)
        _seed_stock_alert_state_in_cursor(cur, part_id, new_on_hand - reserved, int(part.get("order_point") or part.get("min_qty") or 0))
        write_audit(cur, "STOCK_RECEIVED", f"Part={part['part_no']}; qty={quantity}; reference={reference_no}", actor_user_id=actor_user_id)


def _part_id_prefix(area_name: str, spare_type: str) -> str:
    """Build the stable SMK-PH area/type prefix for an automatically assigned item ID.

    Spaces and punctuation in area names become hyphens (e.g. "Machine Shop"
    becomes "MACHINE-SHOP"). Normal is N and Critical is C.
    """
    normalized_type = str(spare_type or "NORMAL").strip().upper()
    if normalized_type not in ("NORMAL", "CRITICAL"):
        raise ValueError("Spare type must be NORMAL or CRITICAL.")
    source = unicodedata.normalize("NFKD", str(area_name or "General"))
    ascii_name = source.encode("ascii", "ignore").decode("ascii")
    area_code = re.sub(r"[^A-Z0-9]+", "-", ascii_name.upper()).strip("-") or "AREA"
    # Keep generated IDs comfortably below parts.part_no VARCHAR(80).
    area_code = area_code[:50].rstrip("-") or "AREA"
    type_code = "N" if normalized_type == "NORMAL" else "C"
    return f"SMK-PH-{area_code}-{type_code}"


def _max_existing_part_sequence(cur, prefix: str) -> int:
    """Recover the highest suffix already in use, including pre-counter installations."""
    cur.execute("SELECT part_no FROM parts WHERE part_no LIKE %s", (prefix + "-%",))
    pattern = re.compile(r"^" + re.escape(prefix) + r"-(\d+)$", re.IGNORECASE)
    maximum = 0
    for row in cur.fetchall():
        match = pattern.match(str(row.get("part_no") or ""))
        if match:
            maximum = max(maximum, int(match.group(1)))
    return maximum


def preview_next_part_no(area_id: int) -> str:
    """Return a non-reserving preview; add_part rechecks under a row lock at save time."""
    with db_cursor() as (_, cur):
        cur.execute("SELECT id, area_name, spare_type, active FROM areas WHERE id=%s LIMIT 1", (int(area_id),))
        area_row = cur.fetchone()
        if not area_row or not int(area_row.get("active", 1)):
            raise ValueError("Selected area is missing or inactive.")
        prefix = _part_id_prefix(str(area_row.get("area_name") or "General"), str(area_row.get("spare_type") or "NORMAL"))
        cur.execute("SELECT last_value FROM part_number_sequences WHERE prefix=%s", (prefix,))
        counter_row = cur.fetchone()
        last_value = int(counter_row.get("last_value") or 0) if counter_row else 0
        next_value = max(last_value, _max_existing_part_sequence(cur, prefix)) + 1
        return f"{prefix}-{next_value:03d}"


def _allocate_part_no(cur, area_row: dict) -> str:
    """Allocate an ID under a database row lock so concurrent registrations cannot collide."""
    prefix = _part_id_prefix(str(area_row.get("area_name") or "General"), str(area_row.get("spare_type") or "NORMAL"))
    # The prefix is the key rather than area_id so duplicate area rows with the same
    # displayed name and type still share one globally unique sequence.
    cur.execute("INSERT IGNORE INTO part_number_sequences (prefix, last_value) VALUES (%s, 0)", (prefix,))
    cur.execute("SELECT last_value FROM part_number_sequences WHERE prefix=%s FOR UPDATE", (prefix,))
    counter_row = cur.fetchone() or {"last_value": 0}
    next_value = max(int(counter_row.get("last_value") or 0), _max_existing_part_sequence(cur, prefix)) + 1
    part_no = f"{prefix}-{next_value:03d}"
    cur.execute("UPDATE part_number_sequences SET last_value=%s WHERE prefix=%s", (next_value, prefix))
    return part_no


def _resolve_area(cur, *, area: str, spare_type: str, area_id: int | None = None) -> dict:
    """Return a valid area row and ensure each part uses its area's spare type."""
    normalized_type = str(spare_type or "NORMAL").strip().upper()
    if normalized_type not in ("NORMAL", "CRITICAL"):
        raise ValueError("Area spare type must be NORMAL or CRITICAL.")
    if area_id is not None:
        cur.execute("SELECT id, area_name, spare_type, active FROM areas WHERE id=%s LIMIT 1", (int(area_id),))
        row = cur.fetchone()
        if not row or not int(row.get("active", 1)):
            raise ValueError("Selected area is missing or inactive.")
        row_type = str(row.get("spare_type") or "NORMAL").upper()
        if row_type != normalized_type:
            raise ValueError("Spare type must match the selected area's type.")
        return row
    area_name = str(area or "General").strip() or "General"
    cur.execute("SELECT id, area_name, spare_type, active FROM areas WHERE area_name=%s AND spare_type=%s AND active=1 ORDER BY id LIMIT 1", (area_name, normalized_type))
    row = cur.fetchone()
    if row:
        return row
    cur.execute("INSERT INTO areas (area_name, spare_type, active) VALUES (%s,%s,1)", (area_name, normalized_type))
    return {"id": int(cur.lastrowid), "area_name": area_name, "spare_type": normalized_type, "active": 1}


def add_part(*, part_no: str = "", description: str, category: str = "", location: str = "Unassigned",
             qty_on_hand: int = 0, min_qty: int = 0, unit_cost: float = 0, supplier: str = "",
             actor_user_id: int, area: str = "General", spare_type: str = "NORMAL", maker: str = "",
             part_number: str = "", machine_used: str = "", lead_time: str = "", maintaining_qty: int = 0,
             order_point: int | None = None, order_quantity: int = 0, unit_cost_currency: str = "PHP",
             remarks: str = "", machine_status: str = "Active", area_id: int | None = None) -> str:
    """Register a spare and return its automatically generated area/type-specific item ID.

    The incoming ``part_no`` is intentionally ignored: all newly registered spare
    records receive a sequential ID generated by the database-backed allocator.
    """
    if not description.strip():
        raise ValueError("Part description is required.")
    if spare_type.upper() not in ("NORMAL", "CRITICAL"):
        raise ValueError("Spare type must be NORMAL or CRITICAL.")
    if min(qty_on_hand, min_qty, maintaining_qty, order_quantity) < 0 or unit_cost < 0:
        raise ValueError("Quantity, minimum stock, and unit cost cannot be negative.")
    area = area.strip() or "General"
    order_point = min_qty if order_point is None else order_point
    with db_cursor() as (_, cur):
        area_row = _resolve_area(cur, area=area, spare_type=spare_type, area_id=area_id)
        area = str(area_row["area_name"])
        spare_type = str(area_row["spare_type"]).upper()
        generated_part_no = _allocate_part_no(cur, area_row)
        cur.execute(
            "INSERT INTO parts (part_no, description, category, area, area_id, spare_type, maker, part_number, machine_used, lead_time, location, qty_on_hand, min_qty, maintaining_qty, order_point, order_quantity, unit_cost, unit_cost_currency, supplier, remarks, machine_status) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (generated_part_no, description.strip(), "", area, int(area_row["id"]), spare_type, maker.strip(), part_number.strip(), machine_used.strip(), lead_time.strip(), location.strip() or "Unassigned", int(qty_on_hand), int(min_qty), int(maintaining_qty), int(order_point), int(order_quantity), unit_cost, (unit_cost_currency.strip().upper() or "PHP"), supplier.strip(), remarks.strip(), machine_status.strip() or "Active")
        )
        part_id = cur.lastrowid
        if qty_on_hand:
            cur.execute("INSERT INTO stock_transactions (part_id, movement_type, qty, reference_no, actor_user_id, notes) VALUES (%s,'OPENING',%s,'OPENING-STOCK',%s,'Initial quantity at part creation')",
                        (part_id, qty_on_hand, actor_user_id))
        _seed_stock_alert_state_in_cursor(cur, part_id, int(qty_on_hand), int(order_point))
        write_audit(cur, "PART_CREATED", f"Part={generated_part_no}; area={area}; type={spare_type.upper()}; opening_qty={qty_on_hand}", actor_user_id=actor_user_id)
    return generated_part_no


def edit_part(*, part_id: int, part_no: str, description: str, area: str, spare_type: str, category: str = "",
              location: str, maker: str, part_number: str, machine_used: str, lead_time: str,
              maintaining_qty: int, order_point: int, order_quantity: int, unit_cost: float,
              unit_cost_currency: str, supplier: str, remarks: str, machine_status: str,
              active: bool, actor_user_id: int, area_id: int | None = None) -> None:
    if not part_no.strip() or not description.strip():
        raise ValueError("Item number and part description are required.")
    if spare_type.upper() not in ("NORMAL", "CRITICAL"):
        raise ValueError("Spare type must be NORMAL or CRITICAL.")
    if min(maintaining_qty, order_point, order_quantity) < 0 or unit_cost < 0:
        raise ValueError("Maintaining quantity, order point, order quantity and unit cost must not be negative.")
    area = area.strip() or "General"
    with db_cursor() as (_, cur):
        area_row = _resolve_area(cur, area=area, spare_type=spare_type, area_id=area_id)
        area = str(area_row["area_name"])
        spare_type = str(area_row["spare_type"]).upper()
        cur.execute("SELECT part_no, qty_on_hand FROM parts WHERE id=%s FOR UPDATE", (part_id,))
        current = cur.fetchone()
        if not current:
            raise ValueError("Part not found.")
        cur.execute(
            "UPDATE parts SET part_no=%s, description=%s, area=%s, area_id=%s, spare_type=%s, category=%s, location=%s, maker=%s, part_number=%s, machine_used=%s, lead_time=%s, maintaining_qty=%s, min_qty=%s, order_point=%s, order_quantity=%s, unit_cost=%s, unit_cost_currency=%s, supplier=%s, remarks=%s, machine_status=%s, active=%s, updated_at=NOW() WHERE id=%s",
            (part_no.strip().upper(), description.strip(), area, int(area_row["id"]), spare_type, "", location.strip() or "Unassigned", maker.strip(), part_number.strip(), machine_used.strip(), lead_time.strip(), int(maintaining_qty), int(order_point), int(order_point), int(order_quantity), unit_cost, unit_cost_currency.strip().upper() or "PHP", supplier.strip(), remarks.strip(), machine_status.strip() or "Active", 1 if active else 0, part_id)
        )
        cur.execute("SELECT COALESCE(SUM(qty_requested-qty_released),0) AS reserved_qty FROM withdrawal_requests WHERE part_id=%s AND status IN ('PENDING_ENGINEER','APPROVED_AWAITING_RELEASE')", (part_id,))
        reserved = int((cur.fetchone() or {}).get("reserved_qty") or 0)
        _seed_stock_alert_state_in_cursor(cur, part_id, int(current.get("qty_on_hand") or 0) - reserved, int(order_point))
        write_audit(cur, "PART_UPDATED" if active else "PART_DEACTIVATED", f"Part ID={part_id}; item={part_no.strip().upper()}; area={area}; active={active}", actor_user_id=actor_user_id)


def adjust_physical_stock(*, part_id: int, new_quantity: int, actor_user_id: int, reference_no: str, notes: str = "") -> int:
    if new_quantity < 0:
        raise ValueError("Physical count cannot be negative.")
    with db_cursor() as (_, cur):
        cur.execute("SELECT part_no, qty_on_hand FROM parts WHERE id=%s FOR UPDATE", (part_id,))
        part = cur.fetchone()
        if not part:
            raise ValueError("Part not found.")
        old_qty = int(part["qty_on_hand"])
        delta = int(new_quantity) - old_qty
        cur.execute("UPDATE parts SET qty_on_hand=%s, updated_at=NOW() WHERE id=%s", (new_quantity, part_id))
        if delta:
            cur.execute("INSERT INTO stock_transactions (part_id, movement_type, qty, reference_no, actor_user_id, notes) VALUES (%s,'ADJUSTMENT',%s,%s,%s,%s)",
                        (part_id, delta, reference_no.strip() or "PHYSICAL-STOCKTAKE", actor_user_id, (notes.strip() or f"Physical inventory count adjusted from {old_qty} to {new_quantity}")[:1000]))
        write_audit(cur, "PHYSICAL_STOCK_COUNT", f"Part={part['part_no']}; before={old_qty}; after={new_quantity}; delta={delta}; reference={reference_no}", actor_user_id=actor_user_id)
    if delta:
        # Separate threshold check starts right after commit, independently of the
        # standard Stock Adjustment email's SMTP latency.
        _trigger_stock_alert_check_async(f"physical stock adjustment part {part_id}", part_id=int(part_id), notify_transitions=True)
        _notify_stock_adjustment(part_id, old_qty, int(new_quantity), delta, actor_user_id, reference_no, notes)
    return delta


def delete_part(*, part_id: int, actor_user_id: int) -> dict:
    """Permanently delete a part and its transaction/request history.

    The UI requires current Admin password, exact part-number confirmation, and
    a confirmation checkbox. Requests still awaiting approval or release block
    deletion. Audit rows remain, with request links detached before old records
    are removed.
    """
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, part_no, description, area, area_id, spare_type, qty_on_hand "
                "FROM parts WHERE id=%s FOR UPDATE",
                (int(part_id),),
            )
            part = cur.fetchone()
            if not part:
                raise ValueError("Part not found; refresh the list and try again.")

            cur.execute(
                "SELECT id, request_no, status FROM withdrawal_requests WHERE part_id=%s FOR UPDATE",
                (int(part_id),),
            )
            request_rows = list(cur.fetchall())
            blocking = [
                r for r in request_rows
                if str(r.get("status", "")).upper() in (
                    "PENDING_ENGINEER", "PENDING_PIC", "APPROVED_AWAITING_RELEASE"
                )
            ]
            if blocking:
                examples = ", ".join(
                    f"{r['request_no']} ({r['status']})" for r in blocking[:5]
                )
                raise ValueError(
                    "This part has a request awaiting approval or physical release. "
                    "Resolve those requests before deleting it: " + examples
                )

            request_ids = [int(r["id"]) for r in request_rows]
            cur.execute("SELECT COUNT(*) AS n FROM stock_transactions WHERE part_id=%s", (int(part_id),))
            transaction_count = int((cur.fetchone() or {}).get("n") or 0)
            if request_ids:
                marks = ",".join(["%s"] * len(request_ids))
                # Preserve the audit details while removing FK references to request rows.
                cur.execute(
                    f"UPDATE audit_log SET request_id=NULL, details=CONCAT('[PART DELETE] ', details) "
                    f"WHERE request_id IN ({marks})",
                    tuple(request_ids),
                )
                cur.execute(
                    f"DELETE FROM approval_tokens WHERE request_id IN ({marks})",
                    tuple(request_ids),
                )
                cur.execute(
                    f"DELETE FROM stock_transactions WHERE request_id IN ({marks})",
                    tuple(request_ids),
                )
            cur.execute("DELETE FROM stock_transactions WHERE part_id=%s", (int(part_id),))
            cur.execute("DELETE FROM stock_alert_state WHERE part_id=%s", (int(part_id),))
            if request_ids:
                marks = ",".join(["%s"] * len(request_ids))
                cur.execute(
                    f"DELETE FROM withdrawal_requests WHERE id IN ({marks})",
                    tuple(request_ids),
                )
            cur.execute("DELETE FROM parts WHERE id=%s", (int(part_id),))
            write_audit(
                cur,
                "SPARE_PART_DELETED",
                f"Deleted part id={part_id}; item={part['part_no']}; description={part['description']}; "
                f"area={part.get('area')}; area_id={part.get('area_id')}; "
                f"on_hand={part.get('qty_on_hand')}; deleted_request_count={len(request_ids)}; "
                "related transaction/request records removed after confirmation; audit details retained.",
                actor_user_id=actor_user_id,
            )
        conn.commit()
        return {
            "part_no": str(part["part_no"]),
            "description": str(part["description"]),
            "transactions_deleted": transaction_count,
            "requests_deleted": len(request_ids),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def delete_area_with_items(*, area_id: int, actor_user_id: int) -> dict:
    """Permanently remove an area and its spare records after checking open requests.

    Historical audit rows are retained with request_id nulled; stock transactions,
    requests, tokens, and stock alert state that require the removed part rows are deleted.
    The caller must have confirmed the admin password, checkbox, and exact area label.
    """
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, area_name, spare_type FROM areas WHERE id=%s FOR UPDATE", (int(area_id),))
            area_row = cur.fetchone()
            if not area_row:
                raise ValueError("Area not found; refresh and try again.")
            cur.execute("SELECT id, part_no FROM parts WHERE area_id=%s FOR UPDATE", (int(area_id),))
            part_rows = list(cur.fetchall())
            part_ids = [int(row["id"]) for row in part_rows]
            request_ids: list[int] = []
            if part_ids:
                marks = ",".join(["%s"] * len(part_ids))
                cur.execute(
                    f"SELECT id, request_no, status FROM withdrawal_requests WHERE part_id IN ({marks}) FOR UPDATE",
                    tuple(part_ids),
                )
                request_rows = list(cur.fetchall())
                blocking = [r for r in request_rows if str(r["status"]).upper() in ("PENDING_ENGINEER", "PENDING_PIC", "APPROVED_AWAITING_RELEASE")]
                if blocking:
                    examples = ", ".join(f"{r['request_no']} ({r['status']})" for r in blocking[:5])
                    raise ValueError("This area has withdrawal requests awaiting approval or release. Resolve those first: " + examples)
                request_ids = [int(r["id"]) for r in request_rows]
                if request_ids:
                    req_marks = ",".join(["%s"] * len(request_ids))
                    # Preserve audit history but remove its FK link to records being deleted.
                    cur.execute(f"UPDATE audit_log SET request_id=NULL, details=CONCAT('[AREA DELETE] ', details) WHERE request_id IN ({req_marks})", tuple(request_ids))
                    cur.execute(f"DELETE FROM approval_tokens WHERE request_id IN ({req_marks})", tuple(request_ids))
                    cur.execute(f"DELETE FROM stock_transactions WHERE request_id IN ({req_marks})", tuple(request_ids))
                cur.execute(f"DELETE FROM stock_transactions WHERE part_id IN ({marks})", tuple(part_ids))
                cur.execute(f"DELETE FROM stock_alert_state WHERE part_id IN ({marks})", tuple(part_ids))
                if request_ids:
                    cur.execute(f"DELETE FROM withdrawal_requests WHERE id IN ({req_marks})", tuple(request_ids))
                cur.execute("DELETE FROM user_area_access WHERE area_id=%s", (int(area_id),))
                cur.execute("DELETE FROM parts WHERE area_id=%s", (int(area_id),))
            else:
                cur.execute("DELETE FROM user_area_access WHERE area_id=%s", (int(area_id),))
            cur.execute("DELETE FROM areas WHERE id=%s", (int(area_id),))
            write_audit(cur, "AREA_DELETED_WITH_ITEMS", f"Deleted area id={area_id}; name={area_row['area_name']}; type={area_row['spare_type']}; removed_parts={len(part_ids)}; removed_requests={len(request_ids)}; audit history retained without request foreign keys.", actor_user_id=actor_user_id)
        conn.commit()
        return {"area_name": str(area_row["area_name"]), "spare_type": str(area_row["spare_type"]), "parts_deleted": len(part_ids), "requests_deleted": len(request_ids)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()



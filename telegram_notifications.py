"""Telegram daily checklist notification sender and standalone scheduler worker.
Run with: python -u telegram_notifications.py --worker
"""
import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
from logging.handlers import RotatingFileHandler
from datetime import date, datetime

import db


_LOGGER = logging.getLogger("smk.telegram_notifications")
_LOGGER.setLevel(logging.INFO)
_LOGGER.propagate = False
if not _LOGGER.handlers:
    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", "%Y-%m-%d %H:%M:%S")
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    _LOGGER.addHandler(console)
    try:
        file_handler = RotatingFileHandler(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "telegram_notifications.log"),
            maxBytes=2_000_000, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        _LOGGER.addHandler(file_handler)
    except Exception as exc:
        _LOGGER.warning("File logging unavailable: %s: %s", type(exc).__name__, exc)


def _log_event(level, event, message):
    """Write to console + rotating file + Admin log table. Never include the bot token."""
    level_name = str(level or "INFO").upper()
    logger_method = getattr(_LOGGER, level_name.lower(), _LOGGER.info)
    logger_method("[%s] %s", event, message)
    try:
        db.log_telegram_notification(level_name, event, message)
    except Exception as exc:
        _LOGGER.error("[ADMIN_LOG_WRITE_FAILED] Could not save event to database: %s: %s", type(exc).__name__, exc)


def _telegram_api_request(bot_token, method, payload=None):
    token = str(bot_token or "").strip()
    if not token:
        raise ValueError("Telegram bot token is blank. Copy the API token from @BotFather.")
    if any(ch.isspace() for ch in token) or token.lower().startswith(("bot", "https://", "http://", "@")):
        raise ValueError("Invalid bot token format. Enter only the token from @BotFather, not a URL, @username, 'bot' prefix, or surrounding spaces.")
    url = f"https://api.telegram.org/bot{token}/{method}"
    data_bytes = urllib.parse.urlencode(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data_bytes, method="POST" if data_bytes is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(body).get("description", body)
        except Exception:
            detail = body or str(exc)
        if exc.code == 404:
            raise RuntimeError("Telegram API returned HTTP 404. Verify the current BotFather token and API URL; group permissions do not cause this token-level 404.") from None
        if exc.code == 401:
            raise RuntimeError("Telegram rejected the bot token (401 Unauthorized). Re-copy the current token from @BotFather.") from None
        if exc.code == 403:
            raise RuntimeError(f"Telegram denied the request (403 Forbidden): {detail}. Confirm the bot is in the target group and allowed to send messages.") from None
        raise RuntimeError(f"Telegram API HTTP {exc.code}: {detail}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not connect to Telegram API: {exc.reason}. Check server internet access, DNS, proxy, or firewall.") from None
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "Telegram API returned an unsuccessful response"))
    return data


def get_telegram_bot_info(bot_token):
    """Verify token independently of group ID and group permissions."""
    return _telegram_api_request(bot_token, "getMe")


def send_telegram_message(bot_token, chat_id, text):
    if not str(chat_id or "").strip():
        raise ValueError("Telegram group Chat ID is blank. Enter the numeric ID of the target group/supergroup.")
    return _telegram_api_request(bot_token, "sendMessage", {
        "chat_id": str(chat_id).strip(), "text": text, "disable_web_page_preview": "true"
    })


def send_daily_report(config, report_date=None):
    area_ids = json.loads(config.get("area_ids") or "[]")
    if not area_ids:
        raise ValueError("No Areas are selected in Admin > Telegram Notifications.")
    message = db.build_telegram_daily_report(area_ids, report_date or date.today())
    send_telegram_message(config.get("bot_token"), config.get("group_chat_id"), message)
    return message


def _same_local_date(value, current_date):
    """Normalize MySQL DATE values, datetime values, and text values."""
    if value is None or value == "":
        return False
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value == current_date
    try:
        return date.fromisoformat(str(value)[:10]) == current_date
    except (TypeError, ValueError):
        return False


def worker():
    now_at_start = datetime.now()
    _log_event("INFO", "WORKER_STARTED", f"Database-polled scheduler started; Python={sys.version.split()[0]}; script={os.path.abspath(__file__)}; server_local_time={now_at_start:%Y-%m-%d %H:%M:%S}; polling_interval=15s; due_check=server_local_clock; send_guard=last_successful_date_and_schedule_time")
    # Log immediately, not five minutes after launch, so the operator can confirm the
    # process is alive as soon as the BAT file is opened.
    _log_event("INFO", "SCHEDULER_HEARTBEAT", f"Initial heartbeat; server_local_time={now_at_start:%Y-%m-%d %H:%M:%S}; timezone={time.tzname}")
    last_attempt_key = None
    last_heartbeat_at = time.monotonic()
    last_config_signature = None
    while True:
        now = datetime.now()
        try:
            config = db.get_telegram_notification_config()
            target = str(config.get("send_time") or "17:00").strip()
            enabled = bool(int(config.get("enabled") or 0))
            sent_date_is_today = _same_local_date(config.get("last_sent_date"), now.date())
            last_sent_time = str(config.get("last_sent_time") or "").strip()
            # A successful send suppresses repeats for that specific scheduled slot,
            # not every possible schedule time for the entire day. If an administrator
            # changes the schedule to a later time, the new slot remains eligible.
            sent_this_slot = sent_date_is_today and last_sent_time == target
            config_signature = (enabled, target, str(config.get("group_chat_id") or ""), str(config.get("area_ids") or "[]"), str(config.get("last_sent_date") or ""), last_sent_time)
            if config_signature != last_config_signature:
                _log_event("INFO", "CONFIG_LOADED", f"enabled={enabled}; send_time={target}; server_local_time={now:%Y-%m-%d %H:%M:%S}; selected_area_ids={config.get('area_ids') or '[]'}; group_chat_id_configured={bool(str(config.get('group_chat_id') or '').strip())}; last_sent_date={config.get('last_sent_date') or 'never'}; last_sent_time={last_sent_time or 'none'}; sent_this_slot={sent_this_slot}")
                last_config_signature = config_signature

            # A visible heartbeat lets Admin and the console show the scheduler is alive,
            # even when the configured send time has not arrived yet.
            if time.monotonic() - last_heartbeat_at >= 60:
                _log_event("INFO", "SCHEDULER_HEARTBEAT", f"Worker is running; enabled={enabled}; now={now:%Y-%m-%d %H:%M:%S}; configured_send_time={target}; sent_this_slot={sent_this_slot}; last_sent_date={config.get('last_sent_date') or 'never'}; last_sent_time={last_sent_time or 'none'}; group_chat_id_configured={bool(str(config.get('group_chat_id') or '').strip())}; area_count={len(json.loads(config.get('area_ids') or '[]'))}")
                last_heartbeat_at = time.monotonic()

            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", target):
                # Config signature change already records the current value. Keep polling
                # at the normal interval rather than spinning or silently terminating.
                pass
            else:
                minute_key = (now.date().isoformat(), target, now.strftime("%H:%M"))
                due = enabled and now.strftime("%H:%M") >= target and not sent_this_slot and last_attempt_key != minute_key
                if enabled and not sent_this_slot and now.strftime("%H:%M") < target and now.second < 20:
                    _log_event("INFO", "WAITING_FOR_SCHEDULE", f"Notification enabled; waiting for configured time {target}; current server-local time={now:%Y-%m-%d %H:%M:%S}.")
                if due:
                    last_attempt_key = minute_key
                    _log_event("INFO", "SEND_ATTEMPT", f"Starting scheduled daily report; report_date={now.date().isoformat()}; configured_send_time={target}; selected_area_ids={config.get('area_ids') or '[]'}")
                    try:
                        send_daily_report(config, now.date())
                        result_text = f"Sent successfully at {now:%Y-%m-%d %H:%M:%S}"
                        db.mark_telegram_notification_result(result_text, now.date(), target)
                        _log_event("INFO", "SEND_SUCCESS", f"Scheduled Telegram report delivered for slot {target} at {now:%Y-%m-%d %H:%M:%S}; recorded last_sent_date={now.date().isoformat()}, last_sent_time={target}.")
                    except Exception as exc:
                        failure = f"{type(exc).__name__}: {exc}"
                        try:
                            db.mark_telegram_notification_result(f"FAILED at {now:%Y-%m-%d %H:%M:%S}: {failure}")
                        except Exception as db_exc:
                            _LOGGER.error("Could not update last notification result: %s: %s", type(db_exc).__name__, db_exc)
                        _log_event("ERROR", "SEND_FAILED", f"Scheduled Telegram send failed at {now:%Y-%m-%d %H:%M:%S}: {failure}")
        except Exception as exc:
            _log_event("ERROR", "WORKER_LOOP_ERROR", f"Scheduler loop error: {type(exc).__name__}: {exc}")
        time.sleep(15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="SMK Telegram daily checklist notification worker")
    parser.add_argument("--worker", action="store_true", help="Run the daily notification scheduler")
    args = parser.parse_args()
    if args.worker:
        try:
            db.init_db()
            _log_event("INFO", "DATABASE_READY", "Database initialized; scheduler log table is ready.")
            worker()
        except KeyboardInterrupt:
            _log_event("WARNING", "WORKER_STOPPED", "Scheduler stopped by Ctrl+C.")
        except Exception as exc:
            _log_event("CRITICAL", "WORKER_FATAL", f"Scheduler could not start: {type(exc).__name__}: {exc}")
            raise
    else:
        parser.print_help()

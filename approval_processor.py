"""Background scheduler for weekly summaries and retries of event-triggered stock threshold alerts.

Email-based Engineer approvals remain disabled. New threshold alerts are created only
after committed physical releases or stock adjustments; the retry loop processes only
known pending transitions and never scans the whole catalogue.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import threading
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from mail_service import log_mail_system_event

ENV_PATH = Path(__file__).resolve().with_name(".env")
load_dotenv(ENV_PATH)


def _reload_worker_settings() -> None:
    load_dotenv(ENV_PATH, override=True)


def _acquire_singleton_worker_lock():
    log_dir = Path(__file__).resolve().parent / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handle = open(log_dir / "approval_processor.lock", "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(" ")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, BlockingIOError):
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(f"pid={os.getpid()}\n")
    handle.flush()
    return handle


def _interval_seconds(args) -> int:
    try:
        configured_interval = int(os.getenv("INVENTORY_SCHEDULER_INTERVAL_SECONDS", "30"))
    except (TypeError, ValueError):
        configured_interval = 30
    interval = args.interval_seconds if args.interval_seconds is not None else configured_interval
    return max(15, min(120, int(interval)))


def _weekly_scheduler_loop(stop_event: threading.Event, interval: int) -> None:
    """Check weekly report mail on its own timer."""
    while not stop_event.is_set():
        _reload_worker_settings()
        try:
            from inventory_notifications import run_scheduled_weekly_summary
            results = run_scheduled_weekly_summary()
            stamp = datetime.now().isoformat(timespec="seconds")
            if results:
                for result in results:
                    print(f"[{stamp}] WEEKLY SUMMARY: {result}", flush=True)
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            try:
                log_mail_system_event("WEEKLY_SUMMARY_TASK", "FAILED", detail)
            except Exception:
                pass
            print(f"[{datetime.now().isoformat(timespec='seconds')}] WEEKLY SUMMARY TASK FAILED: {detail}", file=sys.stderr, flush=True)
        stop_event.wait(interval)


def _stock_alert_retry_interval_seconds() -> int:
    try:
        configured_interval = int(os.getenv("STOCK_ALERT_RETRY_INTERVAL_SECONDS", "60"))
    except (TypeError, ValueError):
        configured_interval = 60
    return max(15, min(300, configured_interval))


def _stock_alert_retry_loop(stop_event: threading.Event, interval: int) -> None:
    """Retry only failed/unconfigured threshold alerts already created by physical movements."""
    while not stop_event.is_set():
        _reload_worker_settings()
        try:
            from inventory_notifications import run_scheduled_stock_alert_retries
            results = run_scheduled_stock_alert_retries()
            stamp = datetime.now().isoformat(timespec="seconds")
            for result in results or []:
                print(f"[{stamp}] STOCK THRESHOLD ALERT: {result}", flush=True)
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            try:
                log_mail_system_event("STOCK_ALERT_RETRY_TASK", "FAILED", detail)
            except Exception:
                pass
            print(f"[{datetime.now().isoformat(timespec='seconds')}] STOCK ALERT RETRY FAILED: {detail}", file=sys.stderr, flush=True)
        stop_event.wait(interval)

def main() -> int:
    parser = argparse.ArgumentParser(description="Run scheduled spare-parts inventory email notifications. Email-based approvals are disabled.")
    parser.add_argument("--once", action="store_true", help="Run inventory notification checks once.")
    parser.add_argument("--loop", action="store_true", help="Run inventory notification checks continuously.")
    parser.add_argument("--interval-seconds", type=int, default=None, help="Override scheduler interval; defaults to 30 seconds.")
    parser.add_argument("--fetch-limit", type=int, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()
    loop = bool(args.loop)
    lock_handle = None
    stop_event = threading.Event()
    weekly_thread = None
    stock_alert_thread = None
    if loop:
        lock_handle = _acquire_singleton_worker_lock()
        if lock_handle is None:
            print("An inventory notification scheduler is already running for this application folder.", flush=True)
            return 0
        print(f"Inventory notification scheduler started (PID {os.getpid()}). Weekly summaries and pending event-triggered stock threshold alert retries are enabled; new threshold alerts are created only after physical releases/adjustments; approvals are system-only.", flush=True)
        weekly_thread = threading.Thread(
            target=_weekly_scheduler_loop,
            args=(stop_event, _interval_seconds(args)),
            name="weekly-summary-scheduler",
            daemon=True,
        )
        weekly_thread.start()
        stock_alert_thread = threading.Thread(
            target=_stock_alert_retry_loop,
            args=(stop_event, _stock_alert_retry_interval_seconds()),
            name="stock-threshold-alert-retry",
            daemon=True,
        )
        stock_alert_thread.start()
    try:
        while True:
            _reload_worker_settings()
            try:
                # In loop mode, the dedicated weekly thread is the only scheduler.
                # One-shot mode executes that same weekly scheduler once.
                if loop:
                    results = []
                else:
                    from inventory_notifications import run_scheduled_inventory_emails
                    results = run_scheduled_inventory_emails()
                stamp = datetime.now().isoformat(timespec="seconds")
                if results:
                    for result in results:
                        print(f"[{stamp}] WEEKLY SUMMARY: {result}", flush=True)
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"
                try:
                    log_mail_system_event("INVENTORY_EMAIL_TASKS", "FAILED", detail)
                except Exception:
                    pass
                print(f"[{datetime.now().isoformat(timespec='seconds')}] INVENTORY EMAIL TASKS FAILED: {detail}", file=sys.stderr, flush=True)
                if not loop:
                    return 1
            if not loop:
                return 0
            stop_event.wait(_interval_seconds(args))
    except KeyboardInterrupt:
        print("Inventory notification scheduler stopped.", flush=True)
        return 130
    finally:
        stop_event.set()
        if weekly_thread is not None:
            weekly_thread.join(timeout=2)
        if stock_alert_thread is not None:
            stock_alert_thread.join(timeout=2)
        if lock_handle is not None:
            lock_handle.close()


if __name__ == "__main__":
    raise SystemExit(main())

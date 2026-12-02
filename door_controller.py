"""LAN integration for the Arduino UNO R4 WiFi RFID storage door.

Commands use HTTP on a trusted local network and a shared API key. The
Arduino remains responsible for relay fail-safe behavior and RFID access.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

_LOG_LOCK = threading.Lock()
BASE_DIR = Path(__file__).resolve().parent


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "enabled"}


def door_config_status() -> dict:
    enabled = _truthy(os.getenv("ARDUINO_DOOR_ENABLED", "0"))
    base_url = os.getenv("ARDUINO_DOOR_BASE_URL", "").strip().rstrip("/")
    api_key = os.getenv("ARDUINO_DOOR_API_KEY", "").strip()
    missing: list[str] = []
    if not base_url:
        missing.append("ARDUINO_DOOR_BASE_URL")
    if not api_key or len(api_key) < 32 or api_key.lower().startswith("replace-"):
        missing.append("ARDUINO_DOOR_API_KEY (use the same unique random key of at least 32 characters in the Arduino sketch)")
    if not enabled:
        message = "Door integration is disabled. RFID remains available as the local backup."
    elif missing:
        message = "Door integration is enabled but not configured: " + ", ".join(missing)
    else:
        message = "Door integration is enabled and settings are present."
    return {"enabled": enabled, "configured": bool(enabled and not missing), "base_url": base_url,
            "message": message, "missing": missing}


def _append_log(action: str, ok: bool, message: str, request_no: str = "", source: str = "") -> None:
    log_dir = BASE_DIR / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        line = json.dumps({
            "time": datetime.now().isoformat(timespec="seconds"),
            "action": action.upper(), "ok": bool(ok), "request_no": request_no,
            "source": source, "message": str(message)[:500],
        }, ensure_ascii=False)
        with _LOG_LOCK:
            with (log_dir / "door_control.log").open("a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        # Door diagnostics must never break the inventory workflow.
        pass


def _request(action: str, *, request_no: str = "", source: str = "", timeout: float | None = None,
             actor_user_id: int | None = None, actor_email: str = "") -> dict:
    cfg = door_config_status()
    if not cfg["enabled"]:
        return {"ok": False, "skipped": True, "message": cfg["message"]}
    if not cfg["configured"]:
        result = {"ok": False, "skipped": False, "message": cfg["message"]}
        _append_log(action, False, result["message"], request_no, source)
        return result
    if action not in {"unlock", "lock", "health"}:
        return {"ok": False, "skipped": False, "message": "Unsupported door action."}

    endpoint = "/api/door/health" if action == "health" else f"/api/door/{action}"
    url = cfg["base_url"] + endpoint
    headers = {"X-API-Key": os.getenv("ARDUINO_DOOR_API_KEY", "").strip(), "Accept": "application/json", "Cache-Control": "no-store"}
    method = "GET" if action == "health" else "POST"
    data = None if method == "GET" else b""
    if request_no:
        headers["X-Request-No"] = request_no[:40]
    if source:
        headers["X-Command-Source"] = source[:40]
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout or float(os.getenv("ARDUINO_DOOR_TIMEOUT_SECONDS", "2.5"))) as response:
            body = response.read(2048).decode("utf-8", errors="replace")
            try:
                payload = json.loads(body) if body else {}
            except json.JSONDecodeError:
                payload = {"response": body[:500]}
            ok = 200 <= int(response.status) < 300 and bool(payload.get("ok", True))
            message = str(payload.get("message") or payload.get("state") or payload.get("relay") or f"HTTP {response.status}")
            result = {"ok": ok, "skipped": False, "message": message, "status_code": int(response.status), "payload": payload}
    except HTTPError as exc:
        try:
            detail = exc.read(1000).decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        result = {"ok": False, "skipped": False, "message": f"Arduino returned HTTP {exc.code}. {detail}".strip(), "status_code": exc.code}
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        result = {"ok": False, "skipped": False, "message": f"Could not contact Arduino at {cfg['base_url']}: {type(exc).__name__}: {exc}"}

    if action != "health":
        _append_log(action, bool(result.get("ok")), result.get("message", ""), request_no, source)
        if action == "unlock" and result.get("ok") and request_no:
            _mark_request_door_unlock(request_no)
        _write_audit(action, result, request_no=request_no, source=source,
                     actor_user_id=actor_user_id, actor_email=actor_email)
    return result


def _mark_request_door_unlock(request_no: str) -> None:
    try:
        from db import db_cursor
        with db_cursor() as (_, cur):
            cur.execute(
                "UPDATE withdrawal_requests SET door_unlock_at=COALESCE(door_unlock_at,NOW()), updated_at=NOW() WHERE request_no=%s",
                (request_no,),
            )
    except Exception as exc:
        _append_log("MARK_UNLOCK", False, f"Door unlocked but request tracking could not be saved: {type(exc).__name__}: {exc}", request_no, "DATABASE")


def _write_audit(action: str, result: dict, *, request_no: str, source: str,
                 actor_user_id: int | None = None, actor_email: str = "") -> None:
    try:
        from db import db_cursor, write_audit
        with db_cursor() as (_, cur):
            request_id = None
            if request_no:
                cur.execute("SELECT id FROM withdrawal_requests WHERE request_no=%s LIMIT 1", (request_no,))
                row = cur.fetchone()
                if row:
                    request_id = int(row["id"])
            details = f"Action={action.upper()}; source={source or 'UNKNOWN'}; ok={bool(result.get('ok'))}; message={result.get('message', '')}"
            write_audit(cur, "ARDUINO_DOOR_COMMAND", details, actor_user_id=actor_user_id,
                        actor_email=actor_email, request_id=request_id)
    except Exception:
        # The hardware command result has already been logged; audit failure should not
        # undo a completed request/receipt transaction or a physical relay action.
        pass


def command_door(action: str, *, request_no: str = "", actor_user_id: int | None = None,
                 actor_email: str = "", source: str = "APPLICATION") -> dict:
    """Send unlock/lock. All commands are idempotent; they never toggle the relay."""
    return _request(action.strip().lower(), request_no=request_no, source=source,
                    actor_user_id=actor_user_id, actor_email=actor_email)


def check_door_health() -> dict:
    """Read Arduino health/status. This does not change the relay state."""
    return _request("health", source="ADMIN_HEALTH_CHECK")

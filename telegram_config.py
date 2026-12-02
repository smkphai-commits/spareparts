"""Shared Telegram API/configuration helpers for the Admin UI and bot worker.

Bot API tokens remain in the application's local .env file, using one key per
Telegram approval profile: TELEGRAM_PROFILE_<profile-id>_BOT_TOKEN.
"""
from __future__ import annotations
import json
import os
import urllib.error
import urllib.request


def token_env_key(profile_id: int) -> str:
    return f"TELEGRAM_PROFILE_{int(profile_id)}_BOT_TOKEN"


def telegram_api_request(token: str, method: str, payload: dict | None = None):
    token = str(token or "").strip()
    if not token:
        raise RuntimeError("Telegram API token is blank. Save the bot token in Administration → Telegram Setup.")
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            description = json.loads(body).get("description", body)
        except (json.JSONDecodeError, AttributeError):
            description = body or str(exc.reason)
        raise RuntimeError(f"Telegram API {method} failed (HTTP {exc.code}): {description}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Cannot connect to Telegram API: {exc.reason}") from None
    try:
        result = json.loads(body)
    except json.JSONDecodeError:
        raise RuntimeError(f"Telegram API {method} returned an invalid JSON response.") from None
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API {method} failed: {result.get('description', 'Telegram API error')}")
    return result.get("result")


def validate_profile(token: str, chat_id: str) -> dict:
    """Test token, target group type and bot membership/permissions."""
    me = telegram_api_request(token, "getMe")
    chat = telegram_api_request(token, "getChat", {"chat_id": str(chat_id).strip()})
    chat_type = str(chat.get("type", "")).lower()
    if chat_type not in ("group", "supergroup"):
        raise RuntimeError(
            f"Configured chat is type {chat_type!r}, not a group. Enter the numeric group chat ID."
        )
    member = telegram_api_request(token, "getChatMember", {"chat_id": str(chat_id).strip(), "user_id": me["id"]})
    status = str(member.get("status", "")).lower()
    if status in ("left", "kicked"):
        raise RuntimeError(f"Bot @{me.get('username', '')} is not a member of {chat.get('title', chat_id)!r}.")
    if status == "restricted" and not member.get("can_send_messages", False):
        raise RuntimeError(f"Bot @{me.get('username', '')} is restricted from sending messages in {chat.get('title', chat_id)!r}.")
    return {"bot_id": me.get("id"), "username": me.get("username", ""), "chat_id": str(chat.get("id", chat_id)),
            "chat_title": chat.get("title", ""), "chat_type": chat_type, "membership": status}

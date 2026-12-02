from __future__ import annotations
from datetime import datetime
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
import os
import smtplib
import ssl

from db import db_cursor


# Keep notification subjects simple for corporate mail filters.
def _standard_subject(kind: str) -> str:
    return f"SMK-PH Spare Parts Monitoring - {kind} - {datetime.now():%Y-%m-%d %H:%M}"




def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _log_email_attempt(
    to_addr: str,
    subject: str,
    result: str,
    details: str = "",
    *,
    purpose: str = "EMAIL",
    request_no: str = "",
    stage: str = "",
    to_recipients: str = "",
    cc_recipients: str = "",
    attachment_names: str = "",
) -> None:
    """Persist mail result plus all To/CC recipients and attachment names."""
    try:
        with db_cursor() as (_, cur):
            cur.execute(
                "INSERT INTO email_send_log (recipient,subject,result,purpose,request_no,stage,details,to_recipients,cc_recipients,attachment_names) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                ((to_addr or "")[:254], (subject or "")[:998], result[:24],
                 (purpose or "EMAIL")[:40], (request_no or "")[:40], (stage or "")[:24],
                 (details or "")[:1000], (to_recipients or "")[:4000], (cc_recipients or "")[:4000],
                 (attachment_names or "")[:4000]),
            )
    except Exception:
        # Mail diagnostics should never mask the send result if the DB is unavailable.
        pass


def log_mail_system_event(event: str, result: str, details: str = "") -> None:
    """Store SMTP/IMAP/poll diagnostics in a separate system-event log."""
    try:
        with db_cursor() as (_, cur):
            cur.execute(
                "INSERT INTO email_system_log (event,result,details) VALUES (%s,%s,%s)",
                ((event or "EVENT")[:40], (result or "INFO")[:24], (details or "")[:1000]),
            )
    except Exception:
        pass


def test_smtp_connection() -> str:
    """Open/authenticate an SMTP session without sending a message."""
    host = _env("SMTP_HOST", "smtp.gmail.com")
    port = int(_env("SMTP_PORT", "587"))
    username = _env("SMTP_USERNAME")
    password = _env("SMTP_PASSWORD")
    try:
        if not host:
            raise RuntimeError("SMTP_HOST is not configured.")
        if username and not password:
            raise RuntimeError("SMTP_USERNAME is set but SMTP_PASSWORD is missing.")
        context = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=context, timeout=20) as smtp:
                if username:
                    smtp.login(username, password)
                smtp.noop()
        else:
            with smtplib.SMTP(host, port, timeout=20) as smtp:
                smtp.ehlo()
                smtp.starttls(context=context)
                smtp.ehlo()
                if username:
                    smtp.login(username, password)
                smtp.noop()
    except Exception as exc:
        details = f"{type(exc).__name__}: {exc}"
        secret = _env("SMTP_PASSWORD")
        if secret:
            details = details.replace(secret, "[REDACTED]")
        log_mail_system_event("SMTP_CONNECTION_TEST", "FAILED", details)
        raise
    message = f"SMTP connection and authentication successful ({host}:{port}). No email was sent."
    log_mail_system_event("SMTP_CONNECTION_TEST", "SUCCESS", message)
    return message


def _normalize_email_values(value) -> list[str]:
    """Accept one address or address collections separated by commas/semicolons/newlines."""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raw_items = [value]
    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        for item in str(raw or "").replace(";", ",").replace("\n", ",").split(","):
            text = item.strip()
            if not text:
                continue
            parsed = (parseaddr(text)[1] or text).strip()
            if "@" not in parsed or parsed.startswith("@") or parsed.endswith("@"):
                raise ValueError(f"Invalid email address: {text}")
            if parsed.casefold() not in seen:
                seen.add(parsed.casefold())
                result.append(parsed)
    return result


def send_email(
    to_addr,
    subject: str,
    text_body: str,
    html_body: str,
    *,
    purpose: str = "EMAIL",
    request_no: str = "",
    stage: str = "",
    cc_addrs=None,
    attachments: list[tuple[str, bytes, str]] | None = None,
) -> None:
    """Send HTML/text mail with optional CC and binary attachments; log full routing."""
    to_list: list[str] = []
    cc_list: list[str] = []
    attachment_names = [str(a[0]) for a in (attachments or [])]
    try:
        to_list = _normalize_email_values(to_addr)
        to_keys = {x.casefold() for x in to_list}
        cc_list = [x for x in _normalize_email_values(cc_addrs) if x.casefold() not in to_keys]
        host = _env("SMTP_HOST", "smtp.gmail.com")
        port = int(_env("SMTP_PORT", "587"))
        username = _env("SMTP_USERNAME")
        password = _env("SMTP_PASSWORD")
        from_addr = _env("SMTP_FROM", username)
        if not to_list or not from_addr:
            raise RuntimeError("At least one To recipient and SMTP_FROM must be configured.")
        if username and not password:
            raise RuntimeError("SMTP_USERNAME is set but SMTP_PASSWORD is missing.")
        if not host:
            raise RuntimeError("SMTP_HOST is not configured.")

        msg = EmailMessage()
        msg["From"] = from_addr
        msg["To"] = ", ".join(to_list)
        if cc_list:
            msg["Cc"] = ", ".join(cc_list)
        msg["Subject"] = subject
        msg.set_content(text_body)
        msg.add_alternative(html_body, subtype="html")
        for attachment in attachments or []:
            if len(attachment) != 3:
                raise ValueError("Each attachment must be (filename, content_bytes, mime_type).")
            filename, payload, mime_type = attachment
            main_type, _, sub_type = str(mime_type or "application/octet-stream").partition("/")
            if not sub_type:
                main_type, sub_type = "application", "octet-stream"
            if not isinstance(payload, (bytes, bytearray)):
                raise TypeError(f"Attachment {filename} content must be bytes.")
            msg.add_attachment(bytes(payload), maintype=main_type, subtype=sub_type, filename=str(filename))

        envelope_recipients = to_list + cc_list
        context = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=context, timeout=30) as smtp:
                if username:
                    smtp.login(username, password)
                refused = smtp.send_message(msg, to_addrs=envelope_recipients)
        else:
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                smtp.ehlo()
                smtp.starttls(context=context)
                smtp.ehlo()
                if username:
                    smtp.login(username, password)
                refused = smtp.send_message(msg, to_addrs=envelope_recipients)
        if refused:
            raise RuntimeError("SMTP refused recipient(s): " + ", ".join(refused.keys()))
    except Exception as exc:
        details = f"{type(exc).__name__}: {exc}; CC={', '.join(cc_list)}; attachments={', '.join(attachment_names)}"
        secret = _env("SMTP_PASSWORD")
        if secret:
            details = details.replace(secret, "[REDACTED]")
        primary_to = to_list[0] if to_list else (str(to_addr or "")[:254])
        _log_email_attempt(primary_to, subject, "FAILED", details, purpose=purpose, request_no=request_no, stage=stage,
                           to_recipients=", ".join(to_list) if to_list else str(to_addr or "")[:4000],
                           cc_recipients=", ".join(cc_list), attachment_names=", ".join(attachment_names))
        raise
    else:
        details = f"SMTP server accepted the message for delivery. To={', '.join(to_list)}; CC={', '.join(cc_list)}; attachments={', '.join(attachment_names)}"
        _log_email_attempt(to_list[0], subject, "SENT", details, purpose=purpose, request_no=request_no, stage=stage,
                           to_recipients=", ".join(to_list), cc_recipients=", ".join(cc_list),
                           attachment_names=", ".join(attachment_names))



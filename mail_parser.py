from __future__ import annotations
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
import hashlib
import re

# Subject remains machine-readable even when a mail client adds "Re:" or localized reply prefixes.
SUBJECT_RE = re.compile(
    r"\[SP-APPROVAL\]\|(?P<request_no>SPR-[A-Z0-9-]+)\|(?P<stage>PIC|ENGINEER)\|(?P<token>[A-Za-z0-9_-]{20,})\|(?P<decision>APPROVE|REJECT)",
    re.IGNORECASE,
)
TOKEN_REDACT_RE = re.compile(r"(\[SP-APPROVAL\]\|[^|\s]+\|(?:PIC|ENGINEER)\|)[^|\s]+(\|(?:APPROVE|REJECT))", re.IGNORECASE)
FIELD_RE = re.compile(r"^\s*(REQUEST_ID|STAGE|TOKEN|DECISION|REASON)\s*=\s*(.*?)\s*$", re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True)
class ParsedApprovalEmail:
    fingerprint: str
    message_id: str
    sender_email: str
    subject: str
    request_no: str
    stage: str
    token: str
    decision: str
    reason: str
    body: str


@dataclass(frozen=True)
class ParseOutcome:
    parsed: ParsedApprovalEmail | None
    looks_like_approval: bool
    reason: str


def _extract_body(message) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        if part.get_content_disposition() == "attachment":
            continue
        content_type = part.get_content_type().lower()
        if content_type not in ("text/plain", "text/html"):
            continue
        try:
            content = part.get_content()
        except Exception:
            try:
                payload = part.get_payload(decode=True) or b""
                content = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
            except Exception:
                continue
        if content_type == "text/plain":
            plain_parts.append(str(content))
        else:
            # Strip tags sufficiently for machine-readable key=value fields.
            html_parts.append(re.sub(r"<[^>]+>", " ", str(content)))
    return "\n".join(plain_parts or html_parts)


def redact_approval_token(subject: str) -> str:
    """Preserve stage/request/decision in logs without persisting the bearer token."""
    return TOKEN_REDACT_RE.sub(r"\1[REDACTED]\2", subject)


def parse_approval_email(raw: bytes) -> ParseOutcome:
    fingerprint = hashlib.sha256(raw).hexdigest()
    try:
        message = BytesParser(policy=policy.default).parsebytes(raw)
    except Exception as exc:
        return ParseOutcome(None, False, f"MIME parse failed: {type(exc).__name__}")

    subject = str(message.get("Subject", ""))
    if "SP-APPROVAL" not in subject.upper():
        return ParseOutcome(None, False, "Not an approval email")

    match = SUBJECT_RE.search(subject)
    if not match:
        return ParseOutcome(None, True, "Approval marker present but subject format is invalid")

    from_values = [str(message.get("From", ""))]
    parsed_addresses = getaddresses(from_values)
    sender = next((addr.strip().lower() for _, addr in parsed_addresses if addr.strip()), "")
    body = _extract_body(message)
    fields: dict[str, str] = {}
    for field_name, value in FIELD_RE.findall(body):
        fields.setdefault(field_name.upper(), value.strip())

    request_no = match.group("request_no").upper()
    stage = match.group("stage").upper()
    token = match.group("token")
    decision = match.group("decision").upper()

    # The request/stage/token/decision in the subject are authoritative. HCL Notes
    # may quote the original body after the prepared reply body or flatten it in a
    # way that leaves older REQUEST_ID/TOKEN/DECISION lines in the quoted portion.
    # Rejecting a reply because quoted body metadata differs can strand a valid
    # engineer approval forever. Security comes from matching the subject token hash,
    # designated approver, expiry, pending status, and non-requestor sender in the DB.

    result = ParsedApprovalEmail(
        fingerprint=fingerprint,
        message_id=str(message.get("Message-ID", "")).strip()[:998],
        sender_email=sender,
        subject=subject[:998],
        request_no=request_no,
        stage=stage,
        token=token,
        decision=decision,
        reason=fields.get("REASON", "").strip(),
        body=body,
    )
    return ParseOutcome(result, True, "Parsed")

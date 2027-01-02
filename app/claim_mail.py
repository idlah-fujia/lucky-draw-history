"""Claim notification email. SMTP is used when configured; otherwise the send is logged without PII."""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from typing import Callable

logger = logging.getLogger(__name__)

SendFn = Callable[[EmailMessage], None]

_sender: SendFn | None = None
_outbox: list[dict[str, str]] = []


def reset_mailer() -> None:
    global _sender
    _sender = None
    _outbox.clear()


def set_mail_sender(sender: SendFn | None) -> None:
    global _sender
    _sender = sender


def sent_messages() -> list[dict[str, str]]:
    return list(_outbox)


def smtp_configured() -> bool:
    return bool(os.environ.get("SMTP_USER", "").strip() and os.environ.get("SMTP_PASS", "").strip())


def notify_recipients() -> list[str]:
    raw = os.environ.get("CLAIM_NOTIFY_TO", "").strip() or "eden@idlah.sg,fujia@idlah.sg"
    return [part.strip() for part in raw.split(",") if part.strip()]


TEST_CLAIM_NOTIFY_TO = ["fujia@idlah.sg"]


def _from_address() -> str:
    return os.environ.get("EMAIL_FROM", "").strip() or os.environ.get("SMTP_USER", "").strip() or "noreply@history.renofiesta.sg"


def _smtp_send(message: EmailMessage) -> None:
    host = os.environ.get("SMTP_HOST", "").strip() or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT", "").strip() or "465")
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=20, context=context) as smtp:
            smtp.login(user, password)
            smtp.send_message(message)
        return
    with smtplib.SMTP(host, port, timeout=20) as smtp:
        smtp.starttls(context=context)
        smtp.login(user, password)
        smtp.send_message(message)


def send_email(*, to: list[str], subject: str, body: str) -> bool:
    record = {"to": ",".join(to), "subject": subject, "body": body}
    _outbox.append(record)
    if _sender is not None:
        message = EmailMessage()
        message["From"] = _from_address()
        message["To"] = ", ".join(to)
        message["Subject"] = subject
        message.set_content(body)
        _sender(message)
        return True
    if not smtp_configured():
        logger.info("claim email skipped; SMTP is not configured")
        return False
    message = EmailMessage()
    message["From"] = _from_address()
    message["To"] = ", ".join(to)
    message["Subject"] = subject
    message.set_content(body)
    try:
        _smtp_send(message)
    except Exception as exc:
        logger.warning("claim email failed (%s)", exc.__class__.__name__)
        return False
    return True


def notify_admins(
    *,
    claim_id: str,
    event: str,
    prize: str,
    designer_name: str,
    id_company: str,
    homeowner_name: str,
    admin_url: str,
    test: bool = False,
) -> None:
    lines = [
        "A designer submitted a Sure-Win Spin prize claim.",
        "",
        f"Claim: {claim_id}",
        f"Event: {event}",
        f"Prize: {prize}",
        f"Designer: {designer_name}",
        f"ID firm: {id_company}",
        f"Homeowner: {homeowner_name}",
        "",
        f"Open the admin view: {admin_url}",
        "Proof files are in the admin view and are not attached to this email.",
    ]
    if test:
        lines.insert(0, "TEST claim. This is not a live prize fulfilment.")
        lines.insert(1, "")
    subject = f"Prize claim submitted · {claim_id}"
    if test:
        subject = f"[TEST] {subject}"
        send_email(to=list(TEST_CLAIM_NOTIFY_TO), subject=subject, body="\n".join(lines))
        return
    send_email(to=notify_recipients(), subject=subject, body="\n".join(lines))


def notify_designer(*, to: str, prize: str, status_url: str) -> None:
    if not to or "@" not in to:
        return
    body = "\n".join(
        [
            "IDLah received your prize claim.",
            f"Prize: {prize}",
            "Prizes will take up to 4 weeks to be delivered after verification.",
            f"Check the status here: {status_url}",
        ]
    )
    send_email(to=[to], subject="Prize claim received", body=body)

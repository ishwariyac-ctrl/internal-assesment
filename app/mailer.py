"""Outgoing mail (OTP and submission confirmation) over SMTP."""
import logging
import smtplib
import ssl
import threading
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Optional

from .config import Config

log = logging.getLogger("bull_assessment.mail")


def configured() -> bool:
    return bool(Config.SMTP_HOST and (Config.SMTP_FROM or Config.SMTP_USER))


def send(to: str, subject: str, body: str) -> Optional[str]:
    """Send one plain-text mail. Returns None on success, or a user-facing error text."""
    if not configured():
        if Config.DEV_FIXED_OTP:
            log.warning("DEV mode, SMTP not configured. Mail NOT sent to %s: %s", to, subject)
            return None
        log.error("SMTP is not configured (SMTP_HOST / SMTP_FROM); cannot mail %s", to)
        return "Mail is not configured on the server. Please contact HR."

    sender = Config.SMTP_FROM or Config.SMTP_USER
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((Config.SMTP_FROM_NAME, sender))
    msg["To"] = to
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    msg.set_content(body)
    try:
        ctx = ssl.create_default_context()
        if Config.SMTP_SSL:
            server = smtplib.SMTP_SSL(Config.SMTP_HOST, Config.SMTP_PORT,
                                      timeout=Config.SMTP_TIMEOUT_SECONDS, context=ctx)
        else:
            server = smtplib.SMTP(Config.SMTP_HOST, Config.SMTP_PORT, timeout=Config.SMTP_TIMEOUT_SECONDS)
        with server as s:
            if not Config.SMTP_SSL and Config.SMTP_STARTTLS:
                s.starttls(context=ctx)
            if Config.SMTP_USER:
                s.login(Config.SMTP_USER, Config.SMTP_PASSWORD)
            s.send_message(msg)
        log.info("Mail sent to %s", to)
        return None
    except Exception as exc:  # noqa: BLE001
        log.error("Mail to %s failed: %s", to, exc)
        return "Could not send the mail. Please try again in a few minutes."


def send_async(to: str, subject: str, body: str) -> None:
    threading.Thread(target=send, args=(to, subject, body), daemon=True).start()

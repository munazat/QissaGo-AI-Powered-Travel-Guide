"""Sends emails over SMTP. Without SMTP settings, dev mode logs the reset code instead."""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from app.core.config import get_settings

log = logging.getLogger("qissago.email")


def send_reset_code(to: str, code: str) -> bool:
    """Returns True if the code was emailed (or logged in dev mode)."""
    s = get_settings()
    if not s.smtp_host:
        if s.app_env == "dev":
            log.warning("SMTP not set. Reset code for %s: %s", to, code)
            return True
        log.error("SMTP not set; cannot send reset code")
        return False

    msg = EmailMessage()
    msg["Subject"] = "QissaGo password reset code"
    msg["From"] = s.smtp_from or s.smtp_user
    msg["To"] = to
    msg.set_content(
        f"Your QissaGo reset code is {code}\n\nIt expires in 15 minutes. If you did not ask for it, ignore this email."
    )
    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15) as smtp:
            smtp.starttls()
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError) as e:
        log.error("Could not send reset email: %s", e)
        return False

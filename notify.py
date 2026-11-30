"""
Email when the MyFitnessPal session expires, once per expiry: a marker file remembers that the
email was sent until the session works again (or a new cookie is configured).
"""

from __future__ import annotations

import hashlib
import os
import smtplib
import sys
import threading
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

_lock = threading.Lock()


def _fingerprint(cookie: str) -> str:
    return hashlib.sha256(cookie.encode()).hexdigest()


def send_email(subject: str, body: str) -> bool:
    """Sends it when SMTP_USER, SMTP_PASSWORD and NOTIFY_TO are set (Gmail by default)."""
    user, password, to = (os.environ.get(k) for k in ("SMTP_USER", "SMTP_PASSWORD", "NOTIFY_TO"))
    if not (user and password and to):
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"MyFitnessPal connector <{user}>"
    msg["To"] = to
    msg.set_content(body)
    try:
        with smtplib.SMTP_SSL(os.environ.get("SMTP_HOST", "smtp.gmail.com"),
                              int(os.environ.get("SMTP_PORT", "465")), timeout=30) as smtp:
            smtp.login(user, password)
            smtp.send_message(msg)
        return True
    except (OSError, smtplib.SMTPException) as e:
        print(f"Could not send the email: {e}", file=sys.stderr)
        return False


class ExpiryNotifier:
    def __init__(self, marker: Path, configured_cookie: str, send=send_email):
        self.marker = marker
        self.source = _fingerprint(configured_cookie)
        self.send = send

    def session_expired(self, error: str) -> None:
        with _lock:
            try:
                if self.marker.read_text(encoding="utf-8").strip() == self.source:
                    return  # already emailed about this cookie
            except OSError:
                pass
            sent = self.send(
                "MyFitnessPal connector: the session expired",
                f"The MyFitnessPal connector for Claude lost its session on {datetime.now():%Y-%m-%d %H:%M}:\n\n"
                f"{error}\n\n"
                "Until a new cookie is set, Claude cannot read or log food in MyFitnessPal. Log in at "
                "myfitnesspal.com (a private window is best, closed without logging out), copy the "
                "__Secure-next-auth.session-token cookie into MFP_SESSION_COOKIE in the connector's .env "
                "and restart the service.\n")
            if sent:
                self.marker.write_text(self.source, encoding="utf-8")

    def session_ok(self) -> None:
        if self.marker.exists():
            with _lock:
                self.marker.unlink(missing_ok=True)

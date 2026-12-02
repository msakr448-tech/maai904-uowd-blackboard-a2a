"""Outgoing email. With SMTP_HOST unset (default) every message lands in the in-app Dev Inbox
(/inbox.html), which plays the role of the student's UOW mailbox in the demo."""
from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from ..config import settings
from .. import db
from ..blackboard.events import BUS

log = logging.getLogger("mail")


def send(to: str, subject: str, body: str, html: str | None = None) -> int:
    cur = db.execute("INSERT INTO mail(to_addr,subject,body,html,created_at) VALUES (?,?,?,?,?)",
                     (to, subject, body, html, db.now()))
    mid = cur.lastrowid
    if settings.smtp_host:
        try:
            msg = EmailMessage()
            msg["From"], msg["To"], msg["Subject"] = settings.mail_from, to, subject
            msg.set_content(body)
            if html:
                msg.add_alternative(html, subtype="html")
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as s:
                s.starttls()
                if settings.smtp_user:
                    s.login(settings.smtp_user, settings.smtp_password)
                s.send_message(msg)
        except Exception as exc:
            log.warning("SMTP send failed, kept in dev inbox: %s", exc)
    BUS.publish("mail.sent", {"id": mid, "to": to, "subject": subject}, "mail")
    return mid

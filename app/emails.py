"""Email sending.

Production sends through a Google Apps Script web app (apps_script/Code.gs),
which calls MailApp on your Google account. The backend POSTs JSON with a
shared secret. Development can log emails instead (EMAIL_MODE=log).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Protocol

import httpx
from psycopg import Connection

from app.config import Settings
from app.errors import ApiError

log = logging.getLogger("bams.email")


class MailError(Exception):
    pass


class Mailer(Protocol):
    def send(self, *, to: str, subject: str, text: str, html: str | None = None) -> None: ...


class AppsScriptMailer:
    def __init__(self, url: str, secret: str, timeout: float = 15.0, transport=None):
        if not url:
            raise MailError("APPS_SCRIPT_URL is not set.")
        self.url = url
        self.secret = secret
        # Apps Script answers POSTs with a redirect; follow it.
        self._client = httpx.Client(timeout=timeout, follow_redirects=True, transport=transport)

    def send(self, *, to: str, subject: str, text: str, html: str | None = None) -> None:
        payload = {"secret": self.secret, "to": to, "subject": subject, "text": text, "html": html or ""}
        try:
            res = self._client.post(self.url, json=payload)
        except httpx.HTTPError as exc:
            raise MailError(f"Email service unreachable: {exc}") from exc
        if res.status_code != 200:
            raise MailError(f"Email service returned HTTP {res.status_code}.")
        try:
            body = res.json()
        except ValueError as exc:
            raise MailError("Email service returned an invalid response.") from exc
        if not body.get("ok"):
            raise MailError(body.get("error", "Email service refused the message."))


@dataclass
class OutboxMailer:
    """Keeps every message in memory. Used in tests and when EMAIL_MODE=log."""

    echo: bool = False
    outbox: list[dict] = field(default_factory=list)

    def send(self, *, to: str, subject: str, text: str, html: str | None = None) -> None:
        self.outbox.append({"to": to, "subject": subject, "text": text, "html": html})
        if self.echo:
            log.info("EMAIL to=%s subject=%s\n%s", to, subject, text)

    def last_to(self, to: str) -> dict | None:
        for msg in reversed(self.outbox):
            if msg["to"] == to:
                return msg
        return None


class FailingMailer:
    """Always fails. Used in tests to check error handling."""

    def send(self, *, to: str, subject: str, text: str, html: str | None = None) -> None:
        raise MailError("simulated failure")


def build_mailer(settings: Settings) -> Mailer:
    if settings.email_mode == "apps_script":
        return AppsScriptMailer(settings.apps_script_url, settings.apps_script_secret)
    return OutboxMailer(echo=True)


def deliver(
    conn: Connection,
    mailer: Mailer,
    *,
    to: str,
    subject: str,
    text: str,
    html: str | None = None,
    kind: str = "",
    order_id: str | None = None,
    critical: bool = False,
) -> bool:
    """Send one email and log the attempt in email_log.

    critical=True (OTP, password reset, email verification): a failure raises 502
    so the user knows to try again. Otherwise a failure is only logged.
    """
    error = None
    try:
        mailer.send(to=to, subject=subject, text=text, html=html)
    except MailError as exc:
        error = str(exc)
        log.warning("email failed kind=%s to=%s: %s", kind, to, error)
    conn.execute(
        """insert into email_log (order_id, customer_email, subject, kind, delivery_status, error,
             body_text, body_html, attempts)
           values (%s, %s, %s, %s, %s, %s, %s, %s, 1)""",
        (order_id, to, subject, kind, "Failed" if error else "Sent", error, text, html),
    )
    if error and critical:
        raise ApiError(502, "We could not send the email right now. Please try again shortly.")
    return error is None


# ---------- templates ----------

STORE_NAME = "Bamsthetics.ng"


def otp_email(code: str, minutes: int) -> tuple[str, str, str]:
    subject = f"{STORE_NAME} admin sign-in code"
    text = (
        f"Your sign-in code is {code}.\n\n"
        f"It expires in {minutes} minutes. If you did not try to sign in, change your password now."
    )
    html = f"<p>Your sign-in code is <strong style='font-size:20px'>{code}</strong>.</p><p>It expires in {minutes} minutes.</p>"
    return subject, text, html


def reset_password_email(link: str, minutes: int) -> tuple[str, str, str]:
    subject = f"Reset your {STORE_NAME} password"
    text = (
        f"We received a request to reset your password.\n\nReset it here: {link}\n\n"
        f"This link expires in {minutes} minutes and works once. If you did not ask for this, ignore this email."
    )
    html = f"<p>We received a request to reset your password.</p><p><a href='{link}'>Reset password</a></p><p>The link expires in {minutes} minutes.</p>"
    return subject, text, html


def verify_email(link: str, hours: int) -> tuple[str, str, str]:
    subject = f"Confirm your {STORE_NAME} email"
    text = f"Welcome to {STORE_NAME}.\n\nConfirm your email here: {link}\n\nThe link expires in {hours} hours."
    html = f"<p>Welcome to {STORE_NAME}.</p><p><a href='{link}'>Confirm my email</a></p>"
    return subject, text, html


def order_confirmation(order_number: str, total_naira: int, lines: list[str]) -> tuple[str, str, str]:
    subject = f"Order {order_number} received"
    body = "\n".join(lines)
    text = f"Thank you for your order {order_number}.\n\n{body}\n\nTotal paid: NGN {total_naira:,}\n"
    html = f"<p>Thank you for your order <strong>{order_number}</strong>.</p><pre>{body}</pre><p>Total paid: NGN {total_naira:,}</p>"
    return subject, text, html


def status_update(order_number: str, status: str, message: str) -> tuple[str, str, str]:
    subject = f"Order {order_number}: {status}"
    text = f"Your order {order_number} is now {status}.\n\n{message}".strip() + "\n"
    return subject, text, f"<p>{text}</p>"


def admin_notice(subject: str, text: str) -> tuple[str, str, str]:
    return f"[{STORE_NAME}] {subject}", text, f"<pre>{text}</pre>"

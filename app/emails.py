"""Email sending.

Production sends through a Google Apps Script web app (apps_script/Code.gs),
which calls MailApp on your Google account. The backend POSTs JSON with a
shared secret. Development can log emails instead (EMAIL_MODE=log).
"""
from __future__ import annotations

import logging
from html import escape as _escape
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
# Branded HTML emails: inline styles and tables so they render in Gmail and Outlook.
# Colours and fonts match the storefront (index.css).

STORE_NAME = "Bamsthetics.ng"
SITE_URL = "https://bamsthetics.ng"
TAGLINE = "Pretty things for pretty lives"

BLUSH = "#FCE7EE"
PETAL = "#FFF6F9"
BERRY = "#D13069"
BERRY_DEEP = "#9C1F4C"
PLUM = "#3A1626"
MUTED = "#7C5666"
BLUSH_DEEP = "#F5C3D3"
SERIF = "'Bodoni Moda', Georgia, 'Times New Roman', serif"
SANS = "Jost, Helvetica, Arial, sans-serif"
SMALL = f"color:{MUTED};font-size:14px;"


def _e(value) -> str:
    return _escape(str(value), quote=True)


def _paragraphs(text: str, style: str = "") -> str:
    out = []
    for chunk in text.split("\n\n"):
        chunk = chunk.strip()
        if not chunk:
            continue
        inner = _e(chunk).replace("\n", "<br>")
        out.append(
            f'<p style="margin:0 0 14px;font-family:{SANS};font-size:16px;line-height:1.6;color:{PLUM};{style}">'
            f"{inner}</p>"
        )
    return "".join(out)


def _button(label: str, href: str) -> str:
    return (
        '<table role="presentation" align="center" cellpadding="0" cellspacing="0" style="margin:28px auto 8px;">'
        f'<tr><td align="center" style="background:{BERRY};border-radius:999px;">'
        f'<a href="{_e(href)}" style="display:inline-block;padding:14px 34px;font-family:{SANS};'
        "font-size:15px;font-weight:600;letter-spacing:0.5px;color:#ffffff;text-decoration:none;\">"
        f"{_e(label)}</a></td></tr></table>"
    )


def _layout(title: str, body_html: str) -> str:
    return f"""<!doctype html>
<html><body style="margin:0;padding:0;background:{PETAL};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{PETAL};padding:32px 12px;">
<tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;background:#ffffff;border-radius:18px;overflow:hidden;border:1px solid {BLUSH_DEEP};">
<tr><td align="center" style="background:{BLUSH};padding:28px 24px;">
<div style="font-family:{SERIF};font-size:28px;font-weight:700;color:{BERRY_DEEP};letter-spacing:0.5px;">Bamsthetics<span style="color:{BERRY};">.ng</span></div>
<div style="font-family:{SANS};font-size:12px;letter-spacing:2px;text-transform:uppercase;color:{MUTED};margin-top:6px;">{TAGLINE}</div>
</td></tr>
<tr><td style="padding:36px 36px 12px;">
<h1 style="margin:0 0 18px;font-family:{SERIF};font-size:26px;font-weight:600;color:{PLUM};">{_e(title)}</h1>
{body_html}
</td></tr>
<tr><td style="padding:8px 36px 32px;">
<div style="height:1px;background:{BLUSH_DEEP};margin-bottom:18px;"></div>
<div style="font-family:{SANS};font-size:12px;line-height:1.6;color:{MUTED};text-align:center;">
Bamsthetics.ng · Abeokuta, Ogun State<br>
<a href="{SITE_URL}" style="color:{BERRY};text-decoration:none;">bamsthetics.ng</a>
</div>
</td></tr>
</table>
</td></tr></table>
</body></html>"""


def otp_email(code: str, minutes: int) -> tuple[str, str, str]:
    subject = f"{STORE_NAME} admin sign-in code"
    text = (
        f"Your sign-in code is {code}.\n\n"
        f"It expires in {minutes} minutes. If you did not try to sign in, change your password now."
    )
    code_box = (
        f'<div style="margin:22px 0;padding:18px;text-align:center;background:{BLUSH};border-radius:14px;'
        f'font-family:{SERIF};font-size:34px;font-weight:700;letter-spacing:10px;color:{BERRY_DEEP};">{_e(code)}</div>'
    )
    body = (
        _paragraphs("Use this code to finish signing in to the Bamsthetics admin.")
        + code_box
        + _paragraphs(f"It expires in {minutes} minutes. If you did not try to sign in, change your password now.", SMALL)
    )
    return subject, text, _layout("Your sign-in code", body)


def reset_password_email(link: str, minutes: int) -> tuple[str, str, str]:
    subject = f"Reset your {STORE_NAME} password"
    text = (
        f"We received a request to reset your password.\n\nReset it here: {link}\n\n"
        f"This link expires in {minutes} minutes and works once. If you did not ask for this, ignore this email."
    )
    body = (
        _paragraphs("We received a request to reset your password.")
        + _button("Reset password", link)
        + _paragraphs(
            f"This link expires in {minutes} minutes and works once. If you did not ask for this, you can ignore this email.",
            SMALL,
        )
    )
    return subject, text, _layout("Reset your password", body)


def verify_email(link: str, hours: int) -> tuple[str, str, str]:
    subject = f"Confirm your {STORE_NAME} email"
    text = f"Welcome to {STORE_NAME}.\n\nConfirm your email here: {link}\n\nThe link expires in {hours} hours."
    body = (
        _paragraphs("Thank you for joining Bamsthetics. Confirm your email to finish setting up your account.")
        + _button("Confirm my email", link)
        + _paragraphs(f"The link expires in {hours} hours.", SMALL)
    )
    return subject, text, _layout("Welcome to Bamsthetics", body)


def order_confirmation(order_number: str, total_naira: int, lines: list[str]) -> tuple[str, str, str]:
    subject = f"Order {order_number} received"
    body_lines = "\n".join(lines)
    text = f"Thank you for your order {order_number}.\n\n{body_lines}\n\nTotal paid: NGN {total_naira:,}\n"
    rows = "".join(
        f'<div style="padding:10px 0;border-bottom:1px solid {BLUSH};font-family:{SANS};font-size:15px;color:{PLUM};">'
        f"{_e(line)}</div>"
        for line in lines
    )
    total = (
        f'<div style="padding:16px 0 0;font-family:{SERIF};font-size:20px;color:{BERRY_DEEP};text-align:right;">'
        f"Total paid: NGN {total_naira:,}</div>"
    )
    body = (
        _paragraphs(f"We've received your order {order_number}. We'll email you as it moves along.")
        + rows
        + total
    )
    return subject, text, _layout("Thank you for your order", body)


def status_update(order_number: str, status: str, message: str) -> tuple[str, str, str]:
    subject = f"Order {order_number}: {status}"
    text = f"Your order {order_number} is now {status}.\n\n{message}".strip() + "\n"
    body = _paragraphs(f"Order {order_number} is now {status}.")
    if message and message.strip():
        body += _paragraphs(message)
    body += _paragraphs("Thank you for shopping with us.", SMALL)
    return subject, text, _layout(f"Order update: {status}", body)


def admin_notice(subject: str, text: str) -> tuple[str, str, str]:
    full_subject = f"[{STORE_NAME}] {subject}"
    body = (
        f'<pre style="font-family:monospace;font-size:13px;white-space:pre-wrap;color:{PLUM};'
        f'background:{PETAL};padding:14px;border-radius:10px;">{_e(text)}</pre>'
    )
    return full_subject, text, _layout(subject, body)

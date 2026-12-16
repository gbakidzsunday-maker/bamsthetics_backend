"""Google Apps Script email sender, and the login rate limiter."""
import json

import httpx
import pytest

from app import ratelimit
from app.config import get_settings
from app.emails import AppsScriptMailer, MailError
from tests.helpers import register_and_verify

URL = "https://script.google.com/macros/s/TEST/exec"


def _mailer(handler):
    return AppsScriptMailer(URL, "shared-secret", transport=httpx.MockTransport(handler))


def test_apps_script_receives_the_message_and_secret():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True})

    _mailer(handler).send(to="ada@example.com", subject="Hi", text="Body", html="<p>Body</p>")
    assert seen["body"] == {"secret": "shared-secret", "to": "ada@example.com", "subject": "Hi",
                            "text": "Body", "html": "<p>Body</p>"}


def test_apps_script_refusal_becomes_a_mail_error():
    mailer = _mailer(lambda r: httpx.Response(200, json={"ok": False, "error": "Daily quota exceeded"}))
    with pytest.raises(MailError, match="quota"):
        mailer.send(to="a@b.co", subject="s", text="t")


def test_apps_script_http_error_becomes_a_mail_error():
    with pytest.raises(MailError, match="HTTP 500"):
        _mailer(lambda r: httpx.Response(500, text="boom")).send(to="a@b.co", subject="s", text="t")


def test_apps_script_redirect_is_followed():
    """Apps Script answers POSTs with a redirect to googleusercontent; the sender must follow it."""

    def handler(request):
        if request.url.host == "script.google.com":
            return httpx.Response(302, headers={"location": "https://script.googleusercontent.com/run"})
        return httpx.Response(200, json={"ok": True})

    _mailer(handler).send(to="a@b.co", subject="s", text="t")  # no exception = success


def test_apps_script_unreachable_becomes_a_mail_error():
    def handler(request):
        raise httpx.ConnectError("no route")

    with pytest.raises(MailError, match="unreachable"):
        _mailer(handler).send(to="a@b.co", subject="s", text="t")


def test_apps_script_needs_a_url():
    with pytest.raises(MailError):
        AppsScriptMailer("", "secret")


def test_login_is_rate_limited_per_ip(client, app, monkeypatch):
    register_and_verify(client, app)
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    ratelimit.reset()
    statuses = [client.post("/auth/login", json={"email": "ada@example.com", "password": "wrong-password"}).status_code
                for _ in range(11)]
    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", False)
    ratelimit.reset()

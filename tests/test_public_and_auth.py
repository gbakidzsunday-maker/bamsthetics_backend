"""Public store endpoints and customer authentication flows."""
from tests.helpers import PASSWORD, last_email, register_and_verify, token_from


def test_health_and_store_config(client):
    assert client.get("/health").json() == {"ok": True}
    settings = client.get("/store-config").json()["settings"]
    assert settings["paystackFeePercent"] == 0.015
    assert settings["customerPaysFee"] is True


def test_errors_use_one_shape(client):
    res = client.post("/auth/login", json={"email": "not-an-email", "password": "x"})
    assert res.status_code == 422
    assert set(res.json().keys()) == {"error"}


def test_register_sends_confirmation_and_signs_in(client, app):
    res = client.post("/auth/register", json={
        "fullName": "Ada Lovelace", "email": "ADA@example.com", "phone": "08012345678", "password": PASSWORD,
    })
    assert res.status_code == 201
    user = res.json()["user"]
    assert user["email"] == "ada@example.com"
    assert user["emailVerified"] is False
    assert "confirm-email?token=" in last_email(app, "ada@example.com")["text"]
    assert client.get("/me").json()["user"]["fullName"] == "Ada Lovelace"


def test_duplicate_email_is_rejected(client):
    body = {"fullName": "Ada Lovelace", "email": "a@example.com", "password": PASSWORD}
    assert client.post("/auth/register", json=body).status_code == 201
    res = client.post("/auth/register", json=body)
    assert res.status_code == 409


def test_weak_password_is_rejected(client):
    res = client.post("/auth/register", json={"fullName": "Ada Lovelace", "email": "a@example.com", "password": "short"})
    assert res.status_code == 422


def test_login_wrong_password_gives_generic_error(client):
    register_and_verify(client, client.app)
    res = client.post("/auth/login", json={"email": "ada@example.com", "password": "wrong-password"})
    assert res.status_code == 401
    assert res.json()["error"] == "Email or password is incorrect."


def test_login_and_logout(client, make_client, app):
    register_and_verify(client, app)
    other = make_client()
    assert other.post("/auth/login", json={"email": "ada@example.com", "password": PASSWORD}).status_code == 200
    assert other.get("/me").json()["user"]["email"] == "ada@example.com"
    assert other.post("/auth/logout").json() == {"ok": True}
    assert other.get("/me").json() == {"user": None}


def test_me_without_session_returns_null_not_401(client):
    res = client.get("/me")
    assert res.status_code == 200 and res.json() == {"user": None}


def test_confirm_email_link_works_once(client, app):
    client.post("/auth/register", json={"fullName": "Ada Lovelace", "email": "ada@example.com", "password": PASSWORD})
    token = token_from(app, "ada@example.com")
    assert client.post("/auth/confirm-email", json={"token": token}).status_code == 200
    assert client.get("/me").json()["user"]["emailVerified"] is True
    assert client.post("/auth/confirm-email", json={"token": token}).status_code == 400


def test_forgot_password_is_generic_for_unknown_email(client, app):
    res = client.post("/auth/forgot-password", json={"email": "nobody@example.com"})
    assert res.status_code == 200 and res.json()["ok"] is True
    assert not any(m["to"] == "nobody@example.com" for m in app.state.mailer.outbox)


def test_reset_password_link_is_single_use(client, app, make_client):
    register_and_verify(client, app)
    res = client.post("/auth/forgot-password", json={"email": "ada@example.com"})
    assert res.status_code == 200
    token = token_from(app, "ada@example.com")
    assert "reset-password?token=" in last_email(app, "ada@example.com")["text"]

    done = client.post("/auth/reset-password", json={"token": token, "newPassword": "brand-new-password"})
    assert done.status_code == 200, done.text
    assert client.post("/auth/reset-password", json={"token": token, "newPassword": "another-password"}).status_code == 400

    fresh = make_client()
    assert fresh.post("/auth/login", json={"email": "ada@example.com", "password": PASSWORD}).status_code == 401
    assert fresh.post("/auth/login", json={"email": "ada@example.com", "password": "brand-new-password"}).status_code == 200


def test_expired_reset_link_is_refused(client, app):
    register_and_verify(client, app)
    client.post("/auth/forgot-password", json={"email": "ada@example.com"})
    token = token_from(app, "ada@example.com")
    with app.state.pool.connection() as conn:
        conn.execute("update password_reset_tokens set expires_at = now() - interval '1 minute'")
    res = client.post("/auth/reset-password", json={"token": token, "newPassword": "brand-new-password"})
    assert res.status_code == 400


def test_registration_fails_cleanly_when_verification_mail_fails(client, app):
    from app.emails import FailingMailer

    app.state.mailer = FailingMailer()
    res = client.post("/auth/register", json={"fullName": "Ada Lovelace", "email": "ada@example.com", "password": PASSWORD})
    assert res.status_code == 502
    # Nothing was saved, so the visitor can simply try again.
    with app.state.pool.connection() as conn:
        assert conn.execute("select count(*) as n from customers").fetchone()["n"] == 0


def test_password_reset_mail_failure_looks_like_success(client, app):
    """Visitors must not learn which emails have accounts from an error message."""
    from app.emails import FailingMailer

    register_and_verify(client, app)
    app.state.mailer = FailingMailer()
    known = client.post("/auth/forgot-password", json={"email": "ada@example.com"})
    unknown = client.post("/auth/forgot-password", json={"email": "nobody@example.com"})
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
    with app.state.pool.connection() as conn:
        assert conn.execute("select count(*) as n from email_log where kind = 'password_reset' and delivery_status = 'Failed'").fetchone()["n"] == 1


def test_newsletter_subscribe_is_idempotent(client):
    first = client.post("/newsletter", json={"email": "fan@example.com"})
    second = client.post("/newsletter", json={"email": "fan@example.com"})
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["welcomeCode"] == "WELCOME10"


def test_public_catalogue_shows_only_visible_products(client):
    assert client.get("/products").json() == {"products": []}
    assert client.get("/categories").json() == {"categories": []}

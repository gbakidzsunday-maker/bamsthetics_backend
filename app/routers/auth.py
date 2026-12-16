"""Customer accounts: register, login, email confirmation, password reset."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request, Response
from psycopg import Connection

from app.config import get_settings
from app.deps import get_customer, get_db, get_mailer
from app.emails import deliver, reset_password_email, verify_email
from app.errors import ApiError
from app.ratelimit import limit
from app.schemas import EmailIn, LoginIn, RegisterIn, ResetIn, TokenIn
from app.security import (
    SESSION_COOKIE, hash_password, hash_token, new_token, verify_password,
)
from app.services.accounts import account_json, create_session, drop_session, frontend_link

router = APIRouter(prefix="/auth")

GENERIC_LOGIN_ERROR = "Email or password is incorrect."


def _send_verification(conn: Connection, mailer, email: str, customer_id) -> None:
    token = new_token()
    hours = get_settings().email_verify_ttl_hours
    conn.execute(
        "update customers set email_verify_token_hash = %s, email_verify_expires_at = %s where id = %s",
        (hash_token(token), datetime.now(timezone.utc) + timedelta(hours=hours), customer_id),
    )
    link = frontend_link("/confirm-email", token=token)
    subject, text, html = verify_email(link, hours)
    deliver(conn, mailer, to=email, subject=subject, text=text, html=html, kind="verify_email", critical=True)


@router.post("/register", dependencies=[Depends(limit("register", 10, 3600))], status_code=201)
def register(body: RegisterIn, response: Response, conn: Connection = Depends(get_db), mailer=Depends(get_mailer)):
    exists = conn.execute("select 1 from customers where email = %s", (body.email,)).fetchone()
    if exists:
        raise ApiError(409, "An account with this email already exists. Try signing in.")
    addr = body.prefill_address
    row = conn.execute(
        """insert into customers (full_name, email, phone, password_hash, home_street, home_landmark,
             home_city, home_state)
           values (%s, %s, %s, %s, %s, %s, %s, %s) returning *""",
        (body.full_name.strip(), body.email, body.phone.strip(), hash_password(body.password),
         addr.street if addr else "", addr.landmark if addr else "",
         addr.city if addr else "", addr.state if addr else ""),
    ).fetchone()
    _send_verification(conn, mailer, body.email, row["id"])
    create_session(conn, response, customer_id=row["id"])
    row = conn.execute("select * from customers where id = %s", (row["id"],)).fetchone()
    return {"user": account_json(conn, row)}


@router.post("/login", dependencies=[Depends(limit("login", 10, 900))])
def login(body: LoginIn, response: Response, conn: Connection = Depends(get_db)):
    row = conn.execute("select * from customers where email = %s", (body.email,)).fetchone()
    if not row or not verify_password(row["password_hash"], body.password):
        raise ApiError(401, GENERIC_LOGIN_ERROR)
    create_session(conn, response, customer_id=row["id"], user_agent="")
    return {"user": account_json(conn, row)}


@router.post("/logout")
def logout(request: Request, response: Response, conn: Connection = Depends(get_db)):
    drop_session(conn, request.cookies.get(SESSION_COOKIE), response, SESSION_COOKIE)
    return {"ok": True}


@router.post("/logout-all")
def logout_all(request: Request, response: Response, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    conn.execute("delete from sessions where customer_id = %s", (customer["id"],))
    drop_session(conn, None, response, SESSION_COOKIE)
    return {"ok": True}


@router.post("/forgot-password", dependencies=[Depends(limit("forgot", 5, 900))])
def forgot_password(body: EmailIn, conn: Connection = Depends(get_db), mailer=Depends(get_mailer)):
    generic = {"ok": True, "message": "If that email has an account, a reset link is on its way."}
    row = conn.execute("select id, email from customers where email = %s", (body.email,)).fetchone()
    if not row:
        return generic
    token = new_token()
    minutes = get_settings().password_reset_ttl_minutes
    conn.execute(
        "insert into password_reset_tokens (token_hash, customer_id, expires_at) values (%s, %s, %s)",
        (hash_token(token), row["id"], datetime.now(timezone.utc) + timedelta(minutes=minutes)),
    )
    link = frontend_link("/reset-password", token=token)
    subject, text, html = reset_password_email(link, minutes)
    # Not critical: a mail failure must look identical to success, so visitors cannot
    # use the error to find out which emails have accounts. The failure is in email_log.
    deliver(conn, mailer, to=row["email"], subject=subject, text=text, html=html,
            kind="password_reset", critical=False)
    return generic


@router.post("/reset-password", dependencies=[Depends(limit("reset", 10, 900))])
def reset_password(body: ResetIn, conn: Connection = Depends(get_db)):
    row = conn.execute(
        "select * from password_reset_tokens where token_hash = %s", (hash_token(body.token),)
    ).fetchone()
    if not row or row["used_at"] is not None or row["expires_at"] < datetime.now(timezone.utc):
        raise ApiError(400, "This reset link is invalid or has expired. Request a new one.")
    conn.execute("update password_reset_tokens set used_at = now() where token_hash = %s", (row["token_hash"],))
    conn.execute("update customers set password_hash = %s, updated_at = now() where id = %s",
                 (hash_password(body.new_password), row["customer_id"]))
    conn.execute("delete from sessions where customer_id = %s", (row["customer_id"],))
    return {"ok": True, "message": "Your password has been reset. You can sign in now."}


@router.post("/confirm-email", dependencies=[Depends(limit("confirm", 20, 900))])
def confirm_email(body: TokenIn, conn: Connection = Depends(get_db)):
    row = conn.execute(
        "select * from customers where email_verify_token_hash = %s", (hash_token(body.token),)
    ).fetchone()
    if not row or (row["email_verify_expires_at"] and row["email_verify_expires_at"] < datetime.now(timezone.utc)):
        raise ApiError(400, "This confirmation link is invalid or has expired.")
    _apply_confirmation(conn, row)
    row = conn.execute("select * from customers where id = %s", (row["id"],)).fetchone()
    return {"ok": True, "message": "Your email is confirmed.", "user": account_json(conn, row)}


def _apply_confirmation(conn: Connection, row: dict) -> None:
    """Confirms the account. If an email change was pending, that email becomes the login."""
    if row["pending_email"]:
        taken = conn.execute("select 1 from customers where email = %s and id <> %s",
                             (row["pending_email"], row["id"])).fetchone()
        if taken:
            raise ApiError(409, "That email is already used by another account.")
        conn.execute(
            "update customers set email = pending_email, pending_email = null, email_verified = true, "
            "email_verify_token_hash = null, email_verify_expires_at = null, updated_at = now() where id = %s",
            (row["id"],),
        )
    else:
        conn.execute(
            "update customers set email_verified = true, email_verify_token_hash = null, "
            "email_verify_expires_at = null, updated_at = now() where id = %s",
            (row["id"],),
        )

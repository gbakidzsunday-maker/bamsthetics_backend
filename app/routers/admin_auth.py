"""Admin sign-in with a password plus a 6-digit code sent by email."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from psycopg import Connection

from app.config import get_settings
from app.deps import get_db, get_mailer, get_optional_admin
from app.emails import deliver, otp_email
from app.errors import ApiError
from app.ratelimit import limit
from app.schemas import AdminLoginIn, AdminSetupIn, Verify2faIn
from app.security import ADMIN_COOKIE, codes_match, hash_password, hash_token, new_numeric_code, new_token, verify_password
from app.services.accounts import create_session, drop_session

router = APIRouter(prefix="/admin")
MAX_CODE_ATTEMPTS = 5


def _actor(admin: dict) -> dict:
    return {"id": str(admin["id"]), "name": admin["name"], "email": admin["email"], "role": admin["role"]}


@router.post("/setup", dependencies=[Depends(limit("admin_setup", 5, 3600))], status_code=201)
def setup(body: AdminSetupIn, response: Response, conn: Connection = Depends(get_db)):
    if conn.execute("select 1 from admins limit 1").fetchone():
        raise ApiError(409, "Setup is already complete. Sign in instead.")
    row = conn.execute(
        "insert into admins (name, email, password_hash, role) values (%s, %s, %s, 'owner') returning *",
        (body.name.strip(), body.email, hash_password(body.password)),
    ).fetchone()
    create_session(conn, response, admin_id=row["id"], cookie=ADMIN_COOKIE)
    return {"authenticated": True, "actor": _actor(row)}


@router.post("/login", dependencies=[Depends(limit("admin_login", 8, 900))])
def login(body: AdminLoginIn, conn: Connection = Depends(get_db), mailer=Depends(get_mailer)):
    admin = conn.execute("select * from admins where email = %s", (body.email,)).fetchone()
    if not admin or not admin["active"] or not verify_password(admin["password_hash"], body.password):
        raise ApiError(401, "Email or password is incorrect.")

    code = new_numeric_code(6)
    challenge = new_token()
    minutes = get_settings().admin_2fa_ttl_minutes
    conn.execute(
        "insert into admin_2fa_challenges (admin_id, challenge_hash, code_hash, expires_at) values (%s, %s, %s, %s)",
        (admin["id"], hash_token(challenge), hash_token(code), datetime.now(timezone.utc) + timedelta(minutes=minutes)),
    )
    subject, text, html = otp_email(code, minutes)
    deliver(conn, mailer, to=admin["email"], subject=subject, text=text, html=html, kind="admin_otp", critical=True)

    payload = {"requiresTwoStep": True, "challengeToken": challenge}
    if get_settings().app_env == "development":
        payload["previewCode"] = code  # only ever shown on a local development machine
    return payload


@router.post("/login/verify-2fa", dependencies=[Depends(limit("admin_2fa", 20, 900))])
def verify_2fa(body: Verify2faIn, response: Response, conn: Connection = Depends(get_db)):
    row = conn.execute(
        """select c.*, a.name, a.email, a.role, a.active from admin_2fa_challenges c
           join admins a on a.id = c.admin_id where c.challenge_hash = %s""",
        (hash_token(body.challenge_token),),
    ).fetchone()
    if not row or row["used_at"] or row["expires_at"] < datetime.now(timezone.utc) or not row["active"]:
        raise ApiError(400, "This code has expired. Sign in again.")
    if row["attempts"] >= MAX_CODE_ATTEMPTS:
        raise ApiError(429, "Too many wrong codes. Sign in again to get a new code.")
    if not codes_match(row["code_hash"], body.code):
        # Return instead of raising, so the failed attempt is saved.
        conn.execute("update admin_2fa_challenges set attempts = attempts + 1 where id = %s", (row["id"],))
        return JSONResponse({"error": "That code is not correct."}, status_code=401)

    conn.execute("update admin_2fa_challenges set used_at = now() where id = %s", (row["id"],))
    conn.execute("update admins set last_login_at = now() where id = %s", (row["admin_id"],))
    create_session(conn, response, admin_id=row["admin_id"], cookie=ADMIN_COOKIE)
    admin = conn.execute("select * from admins where id = %s", (row["admin_id"],)).fetchone()
    return {"authenticated": True, "actor": _actor(admin)}


@router.get("/auth-status")
def auth_status(admin: dict | None = Depends(get_optional_admin)):
    if admin is None:
        return {"authenticated": False, "actor": None}
    return {"authenticated": True, "actor": _actor(admin)}


@router.post("/logout")
def logout(request: Request, response: Response, conn: Connection = Depends(get_db)):
    drop_session(conn, request.cookies.get(ADMIN_COOKIE), response, ADMIN_COOKIE)
    return {"ok": True}

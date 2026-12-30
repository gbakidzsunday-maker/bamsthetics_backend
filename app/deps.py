"""FastAPI dependencies: database, external clients, and who is signed in."""
from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone

from fastapi import Depends, Request
from psycopg import Connection

from app.emails import Mailer
from app.errors import ApiError
from app.flutterwave import Flutterwave
from app.security import ADMIN_COOKIE, SESSION_COOKIE, hash_token
from app.storage import Storage


def get_db(request: Request) -> Iterator[Connection]:
    """One connection per request. Commits on success, rolls back on error."""
    with request.app.state.pool.connection() as conn:
        yield conn


def get_mailer(request: Request) -> Mailer:
    return request.app.state.mailer


def get_storage(request: Request) -> Storage:
    return request.app.state.storage


def get_flutterwave(request: Request) -> Flutterwave:
    return request.app.state.flutterwave


def _subject_id(conn: Connection, token: str | None, column: str) -> str | None:
    if not token:
        return None
    row = conn.execute(
        f"select {column} as subject from sessions "
        f"where token_hash = %s and expires_at > %s and {column} is not null",
        (hash_token(token), datetime.now(timezone.utc)),
    ).fetchone()
    return str(row["subject"]) if row else None


def get_optional_customer(request: Request, conn: Connection = Depends(get_db)) -> dict | None:
    cid = _subject_id(conn, request.cookies.get(SESSION_COOKIE), "customer_id")
    if not cid:
        return None
    return conn.execute("select * from customers where id = %s", (cid,)).fetchone()


def get_customer(customer: dict | None = Depends(get_optional_customer)) -> dict:
    if customer is None:
        raise ApiError(401, "Please sign in to continue.")
    return customer


def get_optional_admin(request: Request, conn: Connection = Depends(get_db)) -> dict | None:
    aid = _subject_id(conn, request.cookies.get(ADMIN_COOKIE), "admin_id")
    if not aid:
        return None
    admin = conn.execute("select id, name, email, role, active from admins where id = %s", (aid,)).fetchone()
    if not admin or not admin["active"]:
        return None
    return admin


def get_admin(admin: dict | None = Depends(get_optional_admin)) -> dict:
    if admin is None:
        raise ApiError(401, "Please sign in to the admin area.")
    return admin


def get_owner(admin: dict = Depends(get_admin)) -> dict:
    if admin["role"] != "owner":
        raise ApiError(403, "Only the owner can do this.")
    return admin

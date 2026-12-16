"""Customer account JSON, sessions and the verify-email / reset-link helpers."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import Response
from psycopg import Connection

from app.config import get_settings
from app.security import SESSION_COOKIE, clear_cookie, hash_token, new_token, set_cookie


def create_session(conn: Connection, response: Response, *, customer_id=None, admin_id=None,
                   cookie: str = SESSION_COOKIE, user_agent: str = "") -> str:
    s = get_settings()
    token = new_token()
    expires = datetime.now(timezone.utc) + timedelta(days=s.session_ttl_days)
    conn.execute(
        "insert into sessions (customer_id, admin_id, token_hash, expires_at, user_agent) "
        "values (%s, %s, %s, %s, %s)",
        (customer_id, admin_id, hash_token(token), expires, user_agent[:200]),
    )
    set_cookie(response, cookie, token, max_age=s.session_ttl_days * 86400)
    return token


def drop_session(conn: Connection, request_token: str | None, response: Response, cookie: str) -> None:
    if request_token:
        conn.execute("delete from sessions where token_hash = %s", (hash_token(request_token),))
    clear_cookie(response, cookie)


def account_json(conn: Connection, customer: dict) -> dict:
    cid = customer["id"]
    addresses = conn.execute(
        "select * from customer_addresses where customer_id = %s order by is_default desc, label",
        (cid,),
    ).fetchall()
    wishlist = conn.execute(
        "select product_id from wishlist_items where customer_id = %s order by created_at",
        (cid,),
    ).fetchall()
    return {
        "id": str(cid),
        "fullName": customer["full_name"],
        "email": customer["email"],
        "pendingEmail": customer["pending_email"] or "",
        "phone": customer["phone"],
        "emailVerified": bool(customer["email_verified"]),
        "homeAddress": {
            "street": customer["home_street"],
            "landmark": customer["home_landmark"],
            "city": customer["home_city"],
            "state": customer["home_state"],
        },
        "addresses": [address_json(a) for a in addresses],
        "wishlist": [str(w["product_id"]) for w in wishlist],
        "notifications": {
            "orderUpdates": bool(customer["notify_order_updates"]),
            "offersAndArrivals": bool(customer["notify_offers"]),
        },
        "createdAt": customer["created_at"].isoformat(),
    }


def address_json(a: dict) -> dict:
    return {
        "id": str(a["id"]),
        "label": a["label"],
        "recipientName": a["recipient_name"],
        "recipientPhone": a["recipient_phone"],
        "street": a["street"],
        "landmark": a["landmark"],
        "city": a["city"],
        "state": a["state"],
        "isDefault": bool(a["is_default"]),
    }


def addresses_json(conn: Connection, customer_id) -> list[dict]:
    rows = conn.execute(
        "select * from customer_addresses where customer_id = %s order by is_default desc, label",
        (customer_id,),
    ).fetchall()
    return [address_json(r) for r in rows]


def frontend_link(path: str, **params: str) -> str:
    from urllib.parse import urlencode

    base = get_settings().allowed_origins[0]
    query = urlencode(params)
    return f"{base}/#{path}" + (f"?{query}" if query else "")

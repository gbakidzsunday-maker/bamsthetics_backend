"""Signed-in customer: profile, addresses, wishlist, orders, complaints."""
from fastapi import APIRouter, Depends, Request, Response
from psycopg import Connection

from app.config import get_settings
from app.deps import get_customer, get_db, get_mailer, get_optional_customer
from app.emails import admin_notice, deliver
from app.errors import ApiError
from app.schemas import (
    AddressIn, ChangePasswordIn, NotificationsIn, PasswordIn, ProfileIn, ReasonIn,
    ComplaintReplyIn, WishlistMergeIn,
)
from app.security import SESSION_COOKIE, hash_password, verify_password
from app.services.accounts import account_json, addresses_json, drop_session
from app.services.catalog import serialize_order
from app.routers.auth import _send_verification
from app.services.pricing import _parse_uuid, is_valid_ng_phone

router = APIRouter(prefix="/me")


def _fresh(conn: Connection, customer_id) -> dict:
    return conn.execute("select * from customers where id = %s", (customer_id,)).fetchone()


@router.get("")
def me(customer: dict | None = Depends(get_optional_customer), conn: Connection = Depends(get_db)):
    """Signed-in user, or {user: null} when signed out. Never a 401, so the page can load quietly."""
    if customer is None:
        return {"user": None}
    return {"user": account_json(conn, customer)}


@router.put("")
def update_profile(body: ProfileIn, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db),
                   mailer=Depends(get_mailer)):
    cid = customer["id"]
    if body.phone is not None and body.phone.strip() and not is_valid_ng_phone(body.phone):
        raise ApiError(400, "Enter a valid Nigerian phone number.")
    email_pending = False
    if body.email and body.email.strip().lower() != customer["email"]:
        new_email = body.email.strip().lower()
        if conn.execute("select 1 from customers where email = %s", (new_email,)).fetchone():
            raise ApiError(409, "That email is already used by another account.")
        conn.execute("update customers set pending_email = %s where id = %s", (new_email, cid))
        _send_verification(conn, mailer, new_email, cid)
        email_pending = True
    home = body.home_address
    conn.execute(
        """update customers set
             full_name = coalesce(%s, full_name),
             phone = coalesce(%s, phone),
             home_street = coalesce(%s, home_street),
             home_landmark = coalesce(%s, home_landmark),
             home_city = coalesce(%s, home_city),
             home_state = coalesce(%s, home_state),
             updated_at = now()
           where id = %s""",
        (body.full_name.strip() if body.full_name else None,
         body.phone.strip() if body.phone is not None else None,
         home.street if home else None, home.landmark if home else None,
         home.city if home else None, home.state if home else None, cid),
    )
    return {"user": account_json(conn, _fresh(conn, cid)), "emailPending": email_pending}


@router.delete("")
def delete_account(body: PasswordIn, request: Request, response: Response,
                   customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    if not verify_password(customer["password_hash"], body.password):
        raise ApiError(400, "Your password is incorrect.")
    conn.execute("delete from customers where id = %s", (customer["id"],))
    drop_session(conn, request.cookies.get(SESSION_COOKIE), response, SESSION_COOKIE)
    return {"ok": True}


@router.post("/change-password")
def change_password(body: ChangePasswordIn, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    if not verify_password(customer["password_hash"], body.current_password):
        raise ApiError(400, "Your current password is incorrect.")
    conn.execute("update customers set password_hash = %s, updated_at = now() where id = %s",
                 (hash_password(body.new_password), customer["id"]))
    return {"ok": True}


@router.post("/confirm-email")
def resend_pending_confirmation(customer: dict = Depends(get_customer), conn: Connection = Depends(get_db),
                                mailer=Depends(get_mailer)):
    """Used by 'Confirm email change now'. It never applies the change without the emailed link:
    if an email change is pending, the confirmation link is sent again to the new address."""
    if customer["pending_email"]:
        _send_verification(conn, mailer, customer["pending_email"], customer["id"])
    elif not customer["email_verified"]:
        _send_verification(conn, mailer, customer["email"], customer["id"])
    return {"user": account_json(conn, _fresh(conn, customer["id"])), "emailResent": True}


@router.put("/settings")
def update_notifications(body: NotificationsIn, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    conn.execute(
        "update customers set notify_order_updates = %s, notify_offers = %s, updated_at = now() where id = %s",
        (body.order_updates, body.offers_and_arrivals, customer["id"]),
    )
    return {"user": account_json(conn, _fresh(conn, customer["id"]))}


# ---------- addresses ----------

def _validate_address(body: AddressIn) -> None:
    if body.recipient_phone and not is_valid_ng_phone(body.recipient_phone):
        raise ApiError(400, "Enter a valid Nigerian phone number for the recipient.")


@router.post("/addresses", status_code=201)
def add_address(body: AddressIn, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    _validate_address(body)
    count = conn.execute("select count(*) as n from customer_addresses where customer_id = %s",
                         (customer["id"],)).fetchone()["n"]
    if count >= 10:
        raise ApiError(400, "You can save up to 10 addresses.")
    conn.execute(
        """insert into customer_addresses (customer_id, label, recipient_name, recipient_phone, street,
             landmark, city, state, is_default)
           values (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (customer["id"], body.label, body.recipient_name, body.recipient_phone, body.street,
         body.landmark, body.city, body.state, count == 0),
    )
    return {"addresses": addresses_json(conn, customer["id"])}


@router.put("/addresses/{address_id}")
def update_address(address_id: str, body: AddressIn, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    _validate_address(body)
    cur = conn.execute(
        """update customer_addresses set label=%s, recipient_name=%s, recipient_phone=%s, street=%s,
             landmark=%s, city=%s, state=%s where id=%s and customer_id=%s""",
        (body.label, body.recipient_name, body.recipient_phone, body.street, body.landmark,
         body.city, body.state, _parse_uuid(address_id) or "00000000-0000-0000-0000-000000000000", customer["id"]),
    )
    if cur.rowcount != 1:
        raise ApiError(404, "Address not found.")
    return {"addresses": addresses_json(conn, customer["id"])}


@router.delete("/addresses/{address_id}")
def delete_address(address_id: str, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    conn.execute("delete from customer_addresses where id = %s and customer_id = %s",
                 (_parse_uuid(address_id) or "00000000-0000-0000-0000-000000000000", customer["id"]))
    return {"addresses": addresses_json(conn, customer["id"])}


@router.post("/addresses/{address_id}/default")
def set_default_address(address_id: str, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    aid = _parse_uuid(address_id)
    exists = conn.execute("select 1 from customer_addresses where id = %s and customer_id = %s",
                          (aid, customer["id"])).fetchone()
    if not exists:
        raise ApiError(404, "Address not found.")
    conn.execute("update customer_addresses set is_default = (id = %s) where customer_id = %s",
                 (aid, customer["id"]))
    return {"addresses": addresses_json(conn, customer["id"])}


# ---------- wishlist ----------

def _wishlist(conn: Connection, cid) -> list[str]:
    rows = conn.execute("select product_id from wishlist_items where customer_id = %s order by created_at",
                        (cid,)).fetchall()
    return [str(r["product_id"]) for r in rows]


@router.post("/wishlist/merge")
def merge_wishlist(body: WishlistMergeIn, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    for raw in body.product_ids:
        pid = _parse_uuid(raw)
        if not pid:
            continue
        conn.execute(
            """insert into wishlist_items (customer_id, product_id)
               select %s, p.id from products p where p.id = %s and p.visible = true
               on conflict do nothing""",
            (customer["id"], pid),
        )
    return {"wishlist": _wishlist(conn, customer["id"])}


@router.post("/wishlist/{product_id}")
def add_wishlist(product_id: str, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    pid = _parse_uuid(product_id)
    if not pid or not conn.execute("select 1 from products where id = %s", (pid,)).fetchone():
        raise ApiError(404, "Product not found.")
    conn.execute("insert into wishlist_items (customer_id, product_id) values (%s, %s) on conflict do nothing",
                 (customer["id"], pid))
    return {"wishlist": _wishlist(conn, customer["id"])}


@router.delete("/wishlist/{product_id}")
def remove_wishlist(product_id: str, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    conn.execute("delete from wishlist_items where customer_id = %s and product_id = %s",
                 (customer["id"], _parse_uuid(product_id) or "00000000-0000-0000-0000-000000000000"))
    return {"wishlist": _wishlist(conn, customer["id"])}


# ---------- orders, payments, complaints ----------

@router.get("/orders")
def my_orders(customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    rows = conn.execute("select * from orders where customer_id = %s order by created_at desc",
                        (customer["id"],)).fetchall()
    return {"orders": [serialize_order(conn, r) for r in rows]}


def _order_for_customer(conn: Connection, customer_id, key: str) -> dict:
    pid = _parse_uuid(key)
    row = conn.execute(
        "select * from orders where customer_id = %s and (order_number = %s or id = %s)",
        (customer_id, key, pid or "00000000-0000-0000-0000-000000000000"),
    ).fetchone()
    if not row:
        raise ApiError(404, "Order not found.")
    return row


@router.get("/orders/{key}")
def my_order(key: str, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    return {"order": serialize_order(conn, _order_for_customer(conn, customer["id"], key))}


@router.post("/orders/{key}/cancel-request")
def request_cancel(key: str, body: ReasonIn, customer: dict = Depends(get_customer), conn: Connection = Depends(get_db),
                   mailer=Depends(get_mailer)):
    order = _order_for_customer(conn, customer["id"], key)
    if order["status"] in ("Shipped", "Delivered", "Cancelled", "Refunded"):
        raise ApiError(409, f"This order is already {order['status'].lower()} and cannot be cancelled.")
    conn.execute("update orders set cancel_requested = true, updated_at = now() where id = %s", (order["id"],))
    store_email = get_settings().store_notify_email
    if store_email:
        subject, text, html = admin_notice(
            f"Cancellation requested for {order['order_number']}",
            f"{order['customer_name']} asked to cancel. Reason: {body.reason or 'not given'}",
        )
        deliver(conn, mailer, to=store_email, subject=subject, text=text, html=html,
                kind="admin_cancel_request", order_id=order["id"])
    return {"ok": True, "message": "Cancellation request sent. We will contact you shortly."}


@router.get("/transactions")
def my_transactions(customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    from app.services.checkout import transaction_json

    rows = conn.execute(
        """select t.*, o.order_number from transactions t
           left join orders o on o.id = t.order_id
           where lower(t.customer_email) = lower(%s) order by t.created_at desc""",
        (customer["email"],),
    ).fetchall()
    return {"transactions": [transaction_json(r, r["order_number"]) for r in rows]}


@router.get("/complaints")
def my_complaints(customer: dict = Depends(get_customer), conn: Connection = Depends(get_db)):
    from app.routers.complaints import complaint_json

    rows = conn.execute(
        "select * from complaints where customer_id = %s or lower(email) = lower(%s) order by created_at desc",
        (customer["id"], customer["email"]),
    ).fetchall()
    return {"complaints": [complaint_json(conn, r) for r in rows]}


@router.post("/complaints/{reference}/reply")
def reply_complaint(reference: str, body: ComplaintReplyIn, customer: dict = Depends(get_customer),
                    conn: Connection = Depends(get_db)):
    from app.routers.complaints import complaint_json

    row = conn.execute(
        "select * from complaints where reference = %s and (customer_id = %s or lower(email) = lower(%s))",
        (reference, customer["id"], customer["email"]),
    ).fetchone()
    if not row:
        raise ApiError(404, "Complaint not found.")
    conn.execute(
        "insert into complaint_messages (complaint_id, author_type, text, photos) values (%s, 'customer', %s, %s)",
        (row["id"], body.text, body.photos),
    )
    conn.execute("update complaints set status = 'In review', updated_at = now() where id = %s", (row["id"],))
    row = conn.execute("select * from complaints where id = %s", (row["id"],)).fetchone()
    return {"complaint": complaint_json(conn, row)}

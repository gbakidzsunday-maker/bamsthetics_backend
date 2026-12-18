"""Admin screens that the dashboard calls: overview, customers, complaint replies, order notes,
bulk actions, category assignment and reorder, discount codes, and the newsletter export."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from psycopg import Connection
from psycopg import errors as pg_errors

from app.deps import get_admin, get_db, get_mailer
from app.emails import deliver, status_update
from app.errors import ApiError
from app.schemas import (
    CategoryAssignIn, ComplaintAdminReplyIn, DiscountCreateIn, DiscountUpdateIn, OrderNoteIn,
    OrdersBulkIn, ORDER_STATUSES, ProductsBulkIn, ReorderIn,
)
from app.services.accounts import account_json
from app.services.catalog import serialize_order, serialize_order_admin, serialize_products
from app.services.pricing import _parse_uuid, load_settings

router = APIRouter(prefix="/admin")
NOT_FOUND = "00000000-0000-0000-0000-000000000000"
OPEN_COMPLAINT_STATUSES = ("Received", "In review", "Awaiting your reply")
SOLD_STATUSES = ("Paid", "Processing", "Shipped", "Ready for pickup", "Delivered")


def _audit(conn: Connection, admin: dict, action: str, detail: str = "") -> None:
    conn.execute("insert into activity_log (actor, action, detail) values (%s, %s, %s)",
                 (admin["email"], action, detail[:500]))


def _order_by_number(conn: Connection, number: str) -> dict:
    row = conn.execute("select * from orders where order_number = %s", (number,)).fetchone()
    if not row:
        raise ApiError(404, "Order not found.")
    return row


def _resolve_ids(raw: list[str]) -> list[str]:
    out = []
    for value in raw:
        pid = _parse_uuid(value)
        if pid:
            out.append(pid)
    return out


# ---------- overview ----------

@router.get("/overview")
def overview(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    threshold = int(load_settings(conn).get("lowStockThreshold", 3))
    today = conn.execute(
        """select count(*) filter (where status <> 'Cancelled') as orders,
                  coalesce(sum(total_naira) filter (where status = any(%s)), 0) as sales
           from orders where created_at >= date_trunc('day', now() at time zone 'Africa/Lagos') at time zone 'Africa/Lagos'""",
        (list(SOLD_STATUSES),),
    ).fetchone()
    waiting = conn.execute(
        "select count(*) as n from orders where status in ('Paid', 'Processing')"
    ).fetchone()["n"]
    low_ids = conn.execute(
        """select distinct p.id from products p
           left join product_simple_variants s on s.product_id = p.id
           left join product_option_variants o on o.product_id = p.id
           where s.stock <= %s or o.stock <= %s""",
        (threshold, threshold),
    ).fetchall()
    low_rows = conn.execute("select * from products where id = any(%s) order by name",
                            ([r["id"] for r in low_ids] or [NOT_FOUND],)).fetchall()
    open_complaints = conn.execute(
        "select count(*) as n from complaints where status = any(%s)", (list(OPEN_COMPLAINT_STATUSES),)
    ).fetchone()["n"]
    pending_reviews = conn.execute("select count(*) as n from reviews where status = 'Pending'").fetchone()["n"]
    failed = conn.execute(
        """select o.order_number, o.customer_name, o.phone, o.email, count(*) as n
           from email_log e join orders o on o.id = e.order_id
           where e.delivery_status = 'Failed'
           group by o.id order by max(e.sent_at) desc limit 20"""
    ).fetchall()
    failed_total = conn.execute(
        "select count(*) as n from email_log where delivery_status = 'Failed' and order_id is not null"
    ).fetchone()["n"]
    return {
        "todaysOrdersCount": int(today["orders"]),
        "todaysSalesNaira": int(today["sales"]),
        "waitingToPackCount": int(waiting),
        "lowStockCount": len(low_rows),
        "lowStockProducts": serialize_products(conn, low_rows),
        "openComplaintsCount": int(open_complaints),
        "pendingReviewsCount": int(pending_reviews),
        "failedEmailsCount": int(failed_total),
        "failedEmailOrders": [
            {"orderNumber": r["order_number"], "customerName": r["customer_name"],
             "phone": r["phone"], "email": r["email"]}
            for r in failed
        ],
    }


# ---------- customers ----------

@router.get("/customers")
def customers(q: str = "", admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    from app.routers.complaints import complaint_json

    needle = f"%{q.strip()}%"
    rows = conn.execute(
        """select * from customers where full_name ilike %s or email ilike %s
           order by created_at desc limit 200""",
        (needle, needle),
    ).fetchall()
    out = []
    for c in rows:
        item = account_json(conn, c)
        orders = conn.execute("select * from orders where customer_id = %s order by created_at desc", (c["id"],)).fetchall()
        complaints = conn.execute(
            "select * from complaints where customer_id = %s or lower(email) = lower(%s) order by created_at desc",
            (c["id"], c["email"]),
        ).fetchall()
        item["orders"] = [serialize_order(conn, o) for o in orders]
        item["complaints"] = [complaint_json(conn, r) for r in complaints]
        out.append(item)
    return {"customers": out}


# ---------- complaints ----------

@router.get("/complaints")
def list_complaints(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    from app.routers.complaints import complaint_json

    rows = conn.execute("select * from complaints order by created_at desc limit 300").fetchall()
    return {"complaints": [complaint_json(conn, r) for r in rows]}


@router.post("/complaints/{reference}/reply")
def reply_complaint(reference: str, body: ComplaintAdminReplyIn, admin: dict = Depends(get_admin),
                    conn: Connection = Depends(get_db), mailer=Depends(get_mailer)):
    from app.routers.complaints import complaint_json

    row = conn.execute("select * from complaints where reference = %s", (reference,)).fetchone()
    if not row:
        raise ApiError(404, "Complaint not found.")
    conn.execute(
        "insert into complaint_messages (complaint_id, author_type, text) values (%s, 'admin', %s)",
        (row["id"], body.text.strip()),
    )
    conn.execute(
        """update complaints set status = %s, order_number = coalesce(%s, order_number), updated_at = now()
           where id = %s""",
        (body.status or "Awaiting your reply", (body.order_number or "").strip() or None, row["id"]),
    )
    deliver(conn, mailer, to=row["email"], subject=f"Update on your complaint {reference}",
            text=f"{body.text.strip()}\n\nReference: {reference}", kind="complaint_reply", critical=False)
    _audit(conn, admin, "complaint_replied", reference)
    row = conn.execute("select * from complaints where id = %s", (row["id"],)).fetchone()
    return {"complaint": complaint_json(conn, row)}


# ---------- order notes, email resend, status preview, bulk status ----------

@router.post("/orders/{order_number}/notes")
def add_note(order_number: str, body: OrderNoteIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    order = _order_by_number(conn, order_number)
    conn.execute("insert into order_private_notes (order_id, author, text) values (%s, %s, %s)",
                 (order["id"], admin["email"], body.text.strip()))
    return {"order": serialize_order_admin(conn, order)}


@router.post("/orders/{order_number}/resend-email")
def resend_email(order_number: str, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db),
                 mailer=Depends(get_mailer)):
    from app.emails import MailError

    order = _order_by_number(conn, order_number)
    failed = conn.execute(
        """select * from email_log where order_id = %s and delivery_status = 'Failed'
           and body_text is not null order by sent_at""",
        (order["id"],),
    ).fetchall()
    if not failed:
        raise ApiError(409, "There are no failed emails to resend for this order.")
    for row in failed:
        try:
            mailer.send(to=row["customer_email"], subject=row["subject"], text=row["body_text"], html=row["body_html"])
            conn.execute("update email_log set delivery_status = 'Sent', error = null where id = %s", (row["id"],))
        except MailError as exc:
            conn.execute("update email_log set attempts = attempts + 1, error = %s where id = %s",
                         (str(exc)[:300], row["id"]))
    _audit(conn, admin, "order_email_resent", order_number)
    return {"order": serialize_order_admin(conn, order)}


@router.get("/orders/{order_number}/status-preview")
def status_preview(order_number: str, status: str, message: str = "", courier: str = "", trackingNote: str = "",
                   reason: str = "", admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    order = _order_by_number(conn, order_number)
    if status not in ORDER_STATUSES:
        raise ApiError(400, "Unknown order status.")
    text_message = message.strip()
    if status == "Shipped" and (courier or trackingNote):
        text_message = "\n".join(p for p in (
            text_message, f"Courier: {courier}" if courier else "", f"Tracking: {trackingNote}" if trackingNote else ""
        ) if p)
    subject, text, _html = status_update(order["order_number"], status, text_message)
    return {"preview": {"subject": subject, "recipientEmail": order["email"], "body": text}}


@router.post("/orders/bulk-status")
def bulk_status(body: OrdersBulkIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db),
                mailer=Depends(get_mailer)):
    if body.status not in ORDER_STATUSES:
        raise ApiError(400, "Unknown order status.")
    if body.status == "Shipped" and (not body.courier.strip() or not body.tracking_note.strip()):
        raise ApiError(400, "Enter the courier and tracking note before marking orders as shipped.")
    updated = 0
    for number in body.order_ids:
        order = conn.execute("select * from orders where order_number = %s", (number,)).fetchone()
        if not order:
            continue
        if order["status"] == body.status:
            # Already in this status: still save courier or tracking details the admin adds afterwards.
            if body.courier.strip() or body.tracking_note.strip():
                conn.execute(
                    """update orders set shipping_courier = coalesce(nullif(%s, ''), shipping_courier),
                         tracking_note = coalesce(nullif(%s, ''), tracking_note), updated_at = now()
                       where id = %s""",
                    (body.courier.strip(), body.tracking_note.strip(), order["id"]),
                )
                updated += 1
            continue
        conn.execute(
            """update orders set status = %s, updated_at = now(),
                 shipping_courier = coalesce(nullif(%s, ''), shipping_courier),
                 tracking_note = coalesce(nullif(%s, ''), tracking_note),
                 shipped_at = case when %s = 'Shipped' then now() else shipped_at end,
                 delivered_at = case when %s = 'Delivered' then now() else delivered_at end
               where id = %s""",
            (body.status, body.courier.strip(), body.tracking_note.strip(), body.status, body.status, order["id"]),
        )
        conn.execute(
            """insert into order_status_history (order_id, from_status, to_status, changed_by, public_message)
               values (%s, %s, %s, %s, %s)""",
            (order["id"], order["status"], body.status, admin["email"], body.tracking_note.strip() or None),
        )
        if body.send_email:
            notify = conn.execute("select notify_order_updates from customers where id = %s",
                                  (order["customer_id"],)).fetchone() if order["customer_id"] else None
            if notify is None or notify["notify_order_updates"]:
                message = f"Courier: {body.courier.strip()}\nTracking: {body.tracking_note.strip()}".strip() \
                    if body.status == "Shipped" else ""
                subject, text, html = status_update(order["order_number"], body.status, message)
                deliver(conn, mailer, to=order["email"], subject=subject, text=text, html=html,
                        kind="status_update", order_id=order["id"])
        updated += 1
    _audit(conn, admin, "orders_bulk_status", f"{updated} -> {body.status}")
    return {"updatedCount": updated}


# ---------- products bulk, category assignment, reorder ----------

@router.post("/products/bulk")
def products_bulk(body: ProductsBulkIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    ids = _resolve_ids(body.product_ids)
    if not ids:
        raise ApiError(400, "Choose at least one product.")
    if body.action in ("change_category", "add_to_category"):
        cat = conn.execute("select id from categories where slug = %s", (body.category_slug or "",)).fetchone()
        if not cat:
            raise ApiError(400, "Choose a valid category.")
    if body.action == "hide":
        n = conn.execute("update products set visible = false, updated_at = now() where id = any(%s)", (ids,)).rowcount
    elif body.action == "show":
        n = conn.execute("update products set visible = true, updated_at = now() where id = any(%s)", (ids,)).rowcount
    elif body.action == "sold_out":
        n = conn.execute("update products set sold_out = true, updated_at = now() where id = any(%s)", (ids,)).rowcount
    elif body.action == "change_category":
        conn.execute("delete from product_categories where product_id = any(%s)", (ids,))
        for pid in ids:
            conn.execute("insert into product_categories (product_id, category_id) values (%s, %s)", (pid, cat["id"]))
        n = len(ids)
    else:  # add_to_category
        for pid in ids:
            conn.execute("insert into product_categories (product_id, category_id) values (%s, %s) "
                         "on conflict do nothing", (pid, cat["id"]))
        n = len(ids)
    _audit(conn, admin, f"products_bulk_{body.action}", str(n))
    return {"updatedCount": int(n)}


@router.post("/categories/{slug}/products")
def assign_products(slug: str, body: CategoryAssignIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    cat = conn.execute("select id from categories where slug = %s", (slug,)).fetchone()
    if not cat:
        raise ApiError(404, "Category not found.")
    ids = _resolve_ids(body.product_ids)
    if body.mode == "move":
        conn.execute("delete from product_categories where product_id = any(%s) and category_id <> %s",
                     (ids, cat["id"]))
    for pid in ids:
        conn.execute("insert into product_categories (product_id, category_id) values (%s, %s) on conflict do nothing",
                     (pid, cat["id"]))
    _audit(conn, admin, "category_products_assigned", f"{slug} {body.mode} {len(ids)}")
    return {"moved": len(ids)}


@router.put("/categories/reorder")
def reorder_categories(body: ReorderIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    """Accepts category ids or slugs, in the new order."""
    for position, key in enumerate(body.ordered_ids):
        cid = _parse_uuid(key)
        conn.execute(
            "update categories set sort_order = %s where id = %s or slug = %s",
            (position, cid or NOT_FOUND, key),
        )
    _audit(conn, admin, "categories_reordered", str(len(body.ordered_ids)))
    return {"ok": True}


# ---------- discount codes ----------

def _discount_json(r: dict) -> dict:
    return {
        "code": r["code"],
        "type": r["type"],
        "value": r["value"],
        "freeDelivery": r["type"] == "free_delivery",
        "minSubtotalNaira": r["min_subtotal_naira"],
        "startsAt": r["starts_at"].isoformat() if r["starts_at"] else None,
        "endsAt": r["ends_at"].isoformat() if r["ends_at"] else None,
        "maxUses": r["max_uses"],
        "oneUsePerCustomer": bool(r["one_use_per_customer"]),
        "label": r["label"],
        "active": bool(r["active"]),
        "usesCount": r["uses_count"],
    }


@router.get("/discounts")
def list_discounts(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    rows = conn.execute("select * from discount_codes order by created_at desc").fetchall()
    return {"discountCodes": [_discount_json(r) for r in rows]}


@router.post("/discounts", status_code=201)
def create_discount(body: DiscountCreateIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    code = body.code.strip().upper()
    if body.type == "percent" and not 1 <= body.value <= 100:
        raise ApiError(400, "A percentage discount must be between 1 and 100.")
    if body.starts_at and body.ends_at and body.ends_at <= body.starts_at:
        raise ApiError(400, "The end date must be after the start date.")
    kind = "free_delivery" if body.free_delivery else body.type
    try:
        row = conn.execute(
            """insert into discount_codes (code, type, value, min_subtotal_naira, starts_at, ends_at, max_uses,
                 one_use_per_customer, label)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning *""",
            (code, kind, 0 if kind == "free_delivery" else body.value, body.min_subtotal_naira,
             body.starts_at, body.ends_at, body.max_uses, body.one_use_per_customer,
             body.label.strip() or code),
        ).fetchone()
    except pg_errors.UniqueViolation as exc:
        raise ApiError(409, "A discount code with this name already exists.") from exc
    _audit(conn, admin, "discount_created", code)
    return {"discountCode": _discount_json(row)}


@router.put("/discounts/{code}")
def update_discount(code: str, body: DiscountUpdateIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    row = conn.execute(
        """update discount_codes set active = coalesce(%s, active), label = coalesce(%s, label),
             max_uses = coalesce(%s, max_uses) where code = %s returning *""",
        (body.active, body.label, body.max_uses, code.strip().upper()),
    ).fetchone()
    if not row:
        raise ApiError(404, "Discount code not found.")
    _audit(conn, admin, "discount_updated", row["code"])
    return {"discountCode": _discount_json(row)}


# ---------- newsletter export ----------

@router.get("/newsletter/export.csv")
def export_newsletter(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    rows = conn.execute("select email, created_at from newsletter_subscribers where unsubscribed = false "
                        "order by created_at").fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["email", "subscribed_at"])
    for r in rows:
        writer.writerow([r["email"], r["created_at"].isoformat()])
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="newsletter-{stamp}.csv"'})

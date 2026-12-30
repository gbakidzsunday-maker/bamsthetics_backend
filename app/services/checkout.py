"""Turns a verified Flutterwave payment into an order. Idempotent per reference."""
from __future__ import annotations

import logging
import secrets
import string

from psycopg import Connection
from psycopg import errors as pg_errors

from app.emails import Mailer, admin_notice, deliver, order_confirmation
from app.errors import ApiError
from app.config import get_settings
from app.security import hash_token
from app.services.pricing import Quote

log = logging.getLogger("bams.checkout")
_ALPHABET = string.ascii_uppercase + string.digits


class StockConflict(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def new_order_number(conn: Connection) -> str:
    for _ in range(5):
        candidate = "BAM" + "".join(secrets.choice(_ALPHABET) for _ in range(7))
        exists = conn.execute("select 1 from orders where order_number = %s", (candidate,)).fetchone()
        if not exists:
            return candidate
    raise ApiError(500, "Could not create an order number. Please try again.")


def transaction_json(row: dict, order_number: str | None = None) -> dict:
    return {
        "id": str(row["id"]),
        "reference": row["reference"],
        "orderNumber": order_number or "",
        "customerEmail": row["customer_email"],
        "amountNaira": row["amount_naira"],
        "status": row["status"],
        "channel": row["channel"] or "",
        "refundedNaira": row["refunded_naira"],
        "createdAt": row["created_at"].isoformat(),
    }


def record_transaction(conn: Connection, *, reference: str, email: str, amount_naira: int,
                       status: str, channel: str | None, provider_id: str | None,
                       order_id=None) -> dict:
    """Insert or update a transaction by reference (never duplicates)."""
    return conn.execute(
        """insert into transactions (reference, order_id, customer_email, amount_naira, status, channel, provider_id, provider)
           values (%s, %s, %s, %s, %s, %s, %s, 'flutterwave')
           on conflict (reference) do update set
             status = case when transactions.status = 'Successful' then transactions.status else excluded.status end,
             order_id = coalesce(transactions.order_id, excluded.order_id),
             provider_id = coalesce(excluded.provider_id, transactions.provider_id)
           returning *""",
        (reference, order_id, email, amount_naira, status, channel, provider_id),
    ).fetchone()


def _decrement_stock(conn: Connection, line: dict) -> None:
    if line["option_variant_id"]:
        cur = conn.execute(
            "update product_option_variants set stock = stock - %s where id = %s and stock >= %s",
            (line["quantity"], line["option_variant_id"], line["quantity"]),
        )
    elif line["stock"] is not None:
        cur = conn.execute(
            "update product_simple_variants set stock = stock - %s "
            "where product_id = %s and label = %s and stock >= %s",
            (line["quantity"], line["product_id"], line["variant_label"], line["quantity"]),
        )
    else:
        return
    if cur.rowcount != 1:
        raise StockConflict(f"Stock for {line['product_name']} changed while you paid.")


def create_order(conn: Connection, mailer: Mailer, *, reference: str, quote: Quote,
                 customer: dict | None, payer: dict, payment_channel: str,
                 provider_id: str | None) -> tuple[dict, dict, str | None]:
    """Creates the order, stock movements, redemption and transaction. Returns (order, txn, guest_token)."""
    guest_token = None
    guest_hash = None
    if customer is None:
        guest_token = secrets.token_urlsafe(24)
        guest_hash = hash_token(guest_token)

    order_number = new_order_number(conn)
    address = payer.get("address") or {}
    address_text = ", ".join(
        p for p in (address.get("street"), address.get("landmark"), address.get("city"), address.get("state")) if p
    )
    order = conn.execute(
        """insert into orders (
             order_number, reference, customer_id, status, customer_name, email, phone,
             recipient_name, recipient_phone, delivery_type, delivery_zone_name, address, note,
             subtotal_naira, discount_code, discount_naira, delivery_fee_naira, paystack_fee_naira,
             total_naira, channel, paystack_verified, guest_token_hash, shipping_weight_grams)
           values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                   %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           returning *""",
        (
            order_number, reference, customer["id"] if customer else None, "Paid",
            payer["customer_name"], payer["email"], payer["phone"],
            payer.get("recipient_name") or None, payer.get("recipient_phone") or None,
            payer["delivery_type"], quote.zone_name, address_text, payer.get("note", ""),
            quote.subtotal, quote.discount_code, quote.discount,
            quote.delivery_fee - quote.delivery_discount, quote.paystack_fee,
            quote.total, payment_channel, True, guest_hash, quote.weight_grams,
        ),
    ).fetchone()

    for line in quote.lines:
        _decrement_stock(conn, line)
        conn.execute(
            """insert into order_items (order_id, product_id, product_name, variant_label, quantity,
                 unit_price_naira, line_total_naira, image_url)
               values (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (order["id"], line["product_id"], line["product_name"], line["variant_label"],
             line["quantity"], line["unit_price_naira"], line["line_total_naira"], line["image_url"]),
        )

    conn.execute(
        "insert into order_status_history (order_id, from_status, to_status, changed_by) values (%s, null, 'Paid', 'system')",
        (order["id"],),
    )
    if quote.discount_code:
        conn.execute(
            "insert into discount_redemptions (code, email, order_id) values (%s, %s, %s)",
            (quote.discount_code, payer["email"], order["id"]),
        )
        conn.execute("update discount_codes set uses_count = uses_count + 1 where code = %s", (quote.discount_code,))

    txn = record_transaction(
        conn, reference=reference, email=payer["email"], amount_naira=quote.total,
        status="Successful", channel=payment_channel, provider_id=provider_id, order_id=order["id"],
    )
    return order, txn, guest_token


def send_order_emails(conn: Connection, mailer: Mailer, order: dict, quote: Quote) -> None:
    lines = [
        f"{l['quantity']} x {l['product_name']}" + (f" ({l['variant_label']})" if l["variant_label"] else "")
        + f" — NGN {l['line_total_naira']:,}"
        for l in quote.lines
    ]
    subject, text, html = order_confirmation(order["order_number"], order["total_naira"], lines)
    deliver(conn, mailer, to=order["email"], subject=subject, text=text, html=html,
            kind="order_confirmation", order_id=order["id"])
    store_email = get_settings().store_notify_email
    if store_email:
        subject, text, html = admin_notice(
            f"New order {order['order_number']}",
            f"{order['customer_name']} ({order['email']}) paid NGN {order['total_naira']:,}.\n"
            f"Delivery: {quote.zone_name}.",
        )
        deliver(conn, mailer, to=store_email, subject=subject, text=text, html=html,
                kind="admin_new_order", order_id=order["id"])


def log_stock_conflict(conn: Connection, reference: str, message: str) -> None:
    conn.execute(
        "insert into activity_log (actor, action, detail) values ('system', 'payment_stock_conflict', %s)",
        (f"{reference}: {message} Refund required.",),
    )
    log.error("stock conflict after payment reference=%s: %s", reference, message)


def is_unique_violation(exc: Exception) -> bool:
    return isinstance(exc, pg_errors.UniqueViolation)

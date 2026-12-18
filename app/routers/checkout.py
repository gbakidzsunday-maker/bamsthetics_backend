"""Checkout: promo codes, totals, Paystack verification, order creation, payment webhook."""
import hmac
import json
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from psycopg import Connection
from psycopg import errors as pg_errors

from app.config import get_settings
from app.deps import get_db, get_mailer, get_optional_customer, get_paystack
from app.errors import ApiError
from app.paystack import Paystack, webhook_signature_valid
from app.ratelimit import limit
from app.schemas import AbandonedIn, PromoIn, ValidateIn, VerifyIn
from app.services.catalog import serialize_order
from app.services.checkout import (
    StockConflict, create_order, log_stock_conflict, record_transaction, send_order_emails, transaction_json,
)
from app.services.pricing import build_quote, evaluate_promo

router = APIRouter()
log = logging.getLogger("bams.checkout")

CHANNEL_NAMES = {"card": "Card", "bank": "Bank Transfer", "bank_transfer": "Bank Transfer", "ussd": "USSD"}


def _address(body_address) -> dict:
    return body_address.model_dump() if body_address else {}


def _require_verified(customer: dict | None) -> None:
    if customer is not None and not customer["email_verified"]:
        raise ApiError(403, "Please confirm your email address before checking out. Check your inbox for the link.")


@router.post("/checkout/promo", dependencies=[Depends(limit("promo", 30, 900))])
def check_promo(body: PromoIn, conn: Connection = Depends(get_db)):
    promo = evaluate_promo(conn, body.code, body.subtotal_naira, body.delivery_fee_naira, body.email)
    return {
        "valid": True,
        "code": promo["code"],
        "discountNaira": promo["discount"],
        "freeDelivery": promo["free_delivery"],
        "deliveryDiscountNaira": promo["delivery_discount"],
        "label": promo["label"],
    }


@router.post("/checkout/validate", dependencies=[Depends(limit("validate", 60, 900))])
def validate_checkout(body: ValidateIn, customer: dict | None = Depends(get_optional_customer),
                      conn: Connection = Depends(get_db)):
    _require_verified(customer)
    email = (body.email or (customer["email"] if customer else "") or "").strip().lower()
    quote = build_quote(
        conn,
        [i.model_dump(by_alias=True) for i in body.items],
        body.delivery_type,
        _address(body.address_fields),
        body.discount_code,
        email,
    )
    return {
        "valid": True,
        "reference": body.reference,
        "subtotalNaira": quote.subtotal,
        "discountNaira": quote.discount,
        "discountCode": quote.discount_code,
        "freeDelivery": quote.free_delivery,
        "deliveryDiscountNaira": quote.delivery_discount,
        "deliveryFeeNaira": quote.delivery_fee,
        "deliveryZone": quote.zone_name,
        "deliveryWeightGrams": quote.weight_grams,
        "paystackFeeNaira": quote.paystack_fee,
        "totalNaira": quote.total,
    }


@router.post("/checkout/verify", dependencies=[Depends(limit("verify", 30, 900))])
def verify_checkout(body: VerifyIn, customer: dict | None = Depends(get_optional_customer),
                    conn: Connection = Depends(get_db), paystack: Paystack = Depends(get_paystack),
                    mailer=Depends(get_mailer)):
    _require_verified(customer)

    # Idempotent: the same reference always returns the same order.
    existing = conn.execute("select * from orders where reference = %s", (body.reference,)).fetchone()
    if existing:
        txn = conn.execute("select * from transactions where reference = %s", (body.reference,)).fetchone()
        return {"order": serialize_order(conn, existing), "transaction": transaction_json(txn, existing["order_number"])}

    pay = paystack.verify(body.reference)  # raises ApiError if Paystack cannot confirm
    payer_email = body.email.strip().lower()
    channel = CHANNEL_NAMES.get(str(pay.get("channel", "")).lower(), body.pay_channel)
    paid_kobo = int(pay.get("amount") or 0)

    if pay.get("status") != "success":
        record_transaction(conn, reference=body.reference, email=payer_email, amount_naira=paid_kobo // 100,
                           status="Failed", channel=channel, paystack_id=str(pay.get("id") or ""))
        return JSONResponse({"error": "The payment was not completed. Please try again."}, status_code=400)

    quote = build_quote(
        conn,
        [i.model_dump(by_alias=True) for i in body.items],
        body.delivery_type,
        _address(body.address_fields),
        body.discount_code,
        payer_email,
    )
    if pay.get("currency", "NGN") != "NGN" or paid_kobo != quote.total * 100:
        record_transaction(conn, reference=body.reference, email=payer_email, amount_naira=paid_kobo // 100,
                           status="Failed", channel=channel, paystack_id=str(pay.get("id") or ""))
        return JSONResponse(
            {"error": "Your order total changed since you started checkout. Please review your bag and try again."},
            status_code=400,
        )

    payer = {
        "customer_name": body.customer_name.strip(),
        "email": payer_email,
        "phone": body.phone.strip(),
        "recipient_name": body.recipient_name.strip(),
        "recipient_phone": body.recipient_phone.strip(),
        "delivery_type": body.delivery_type,
        "address": _address(body.address_fields),
        "note": body.note.strip(),
    }
    try:
        # Savepoint: if stock conflicts, the order part rolls back but the payment record is kept.
        with conn.transaction():
            order, txn, guest_token = create_order(
                conn, mailer, reference=body.reference, quote=quote, customer=customer, payer=payer,
                paystack_channel=channel, paystack_id=str(pay.get("id") or ""),
            )
    except StockConflict as exc:
        record_transaction(conn, reference=body.reference, email=payer_email, amount_naira=quote.total,
                           status="Successful", channel=channel, paystack_id=str(pay.get("id") or ""))
        log_stock_conflict(conn, body.reference, exc.message)
        return JSONResponse(
            {"error": "Your payment went through but an item just sold out. We will contact you about a refund or replacement."},
            status_code=409,
        )
    except pg_errors.UniqueViolation:
        # A parallel request created the order first; return that one.
        order = conn.execute("select * from orders where reference = %s", (body.reference,)).fetchone()
        txn = conn.execute("select * from transactions where reference = %s", (body.reference,)).fetchone()
        return {"order": serialize_order(conn, order), "transaction": transaction_json(txn, order["order_number"])}

    send_order_emails(conn, mailer, order, quote)
    payload = {"order": serialize_order(conn, order), "transaction": transaction_json(txn, order["order_number"])}
    if guest_token:
        payload["trackingToken"] = guest_token
    return payload


@router.post("/transactions/abandoned", dependencies=[Depends(limit("abandoned", 30, 900))])
def abandoned(body: AbandonedIn, conn: Connection = Depends(get_db)):
    record_transaction(conn, reference=body.reference, email=body.email.strip().lower(),
                       amount_naira=body.amount_naira, status="Abandoned", channel=None, paystack_id=None)
    return {"ok": True}


@router.post("/transactions/failed", dependencies=[Depends(limit("failed", 30, 900))])
def failed(body: AbandonedIn, conn: Connection = Depends(get_db)):
    record_transaction(conn, reference=body.reference, email=body.email.strip().lower(),
                       amount_naira=body.amount_naira, status="Failed", channel=None, paystack_id=None)
    return {"ok": True}


@router.get("/orders/track/{order_number}")
def track_order(order_number: str, token: str = "", email: str = "", conn: Connection = Depends(get_db)):
    """Guests look up an order with the tracking token from the confirmation page, or with the
    order number and the email used at checkout. Both return the same limited view."""
    from app.security import hash_token

    row = conn.execute("select * from orders where order_number = %s", (order_number,)).fetchone()
    not_found = ApiError(404, "We could not find that order. Check the link from your confirmation email, "
                              "or the order number and email you used.")
    if not row:
        raise not_found
    if token:
        if not row["guest_token_hash"] or not hmac.compare_digest(row["guest_token_hash"], hash_token(token)):
            raise not_found
    elif email:
        if (row["email"] or "").lower() != email.strip().lower():
            raise not_found
    else:
        raise not_found
    full = serialize_order(conn, row)
    public = {k: full[k] for k in (
        "orderNumber", "status", "deliveryType", "deliveryZone", "subtotalNaira", "discountNaira",
        "deliveryFeeNaira", "paystackFeeNaira", "totalNaira", "shippingCourier", "trackingNote",
        "createdAt", "items")}
    return {"order": public}


def _verify_signature_and_handle(pool, secret: str, raw: bytes, signature: str | None) -> None:
    if not webhook_signature_valid(secret, raw, signature):
        raise ApiError(401, "Invalid signature.")
    event = json.loads(raw.decode("utf-8"))
    if event.get("event") != "charge.success":
        return
    data = event.get("data") or {}
    reference = data.get("reference")
    if not reference:
        return
    with pool.connection() as conn:
        existing = conn.execute("select 1 from orders where reference = %s", (reference,)).fetchone()
        if existing:
            return
        record_transaction(
            conn, reference=reference, email=((data.get("customer") or {}).get("email") or "").lower(),
            amount_naira=int(data.get("amount") or 0) // 100, status="Successful",
            channel=CHANNEL_NAMES.get(str(data.get("channel", "")).lower()), paystack_id=str(data.get("id") or ""),
        )
        conn.execute(
            "insert into activity_log (actor, action, detail) values ('paystack', 'webhook_payment', %s)",
            (f"{reference} paid but no order yet. Order is created when the customer returns to the site.",),
        )


@router.post("/webhooks/paystack")
async def paystack_webhook(request: Request):
    raw = await request.body()
    settings = get_settings()
    signature = request.headers.get("x-paystack-signature")
    await run_in_threadpool(_verify_signature_and_handle, request.app.state.pool,
                            settings.paystack_secret_key, raw, signature)
    return {"ok": True}

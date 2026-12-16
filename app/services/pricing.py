"""Server-side pricing: never trust totals sent by the browser."""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from psycopg import Connection

from app.errors import ApiError
from app.fees import paystack_fee
from app.services.shipping import fee_for_weight, load_active_locations, match_location

MAX_QTY_PER_LINE = 20
MAX_LINES = 40
PICKUP_ID = "abeokuta-pickup"
PHONE_RE = re.compile(r"^(0[789]\d{9}|\+234[789]\d{9})$")


def is_valid_ng_phone(phone: str) -> bool:
    return bool(PHONE_RE.match(re.sub(r"[\s()-]", "", phone or "")))


@dataclass
class Quote:
    lines: list[dict] = field(default_factory=list)
    subtotal: int = 0
    weight_grams: int = 0
    discount: int = 0
    discount_code: str | None = None
    free_delivery: bool = False
    zone_id: str = ""
    zone_name: str = ""
    delivery_fee: int = 0
    delivery_discount: int = 0
    paystack_fee: int = 0
    total: int = 0


def load_pickup(conn: Connection) -> dict:
    row = conn.execute("select * from delivery_zones where id = %s", (PICKUP_ID,)).fetchone()
    if not row:
        raise ApiError(500, "The pickup point is not configured.")
    return row


def load_settings(conn: Connection) -> dict:
    row = conn.execute("select data from store_settings where id = 1").fetchone()
    return row["data"] if row else {}


def _parse_uuid(value: str) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError):
        return None


def evaluate_promo(
    conn: Connection, code: str, subtotal: int, delivery_fee: int, email: str
) -> dict:
    """Checks a discount code. Returns the discount amounts; raises ApiError when invalid."""
    code = (code or "").strip().upper()
    row = conn.execute("select * from discount_codes where code = %s", (code,)).fetchone()
    if not row or not row["active"]:
        raise ApiError(400, "That discount code is not valid.")
    now = datetime.now(timezone.utc)
    if row["starts_at"] and now < row["starts_at"]:
        raise ApiError(400, "This discount code is not active yet.")
    if row["ends_at"] and now > row["ends_at"]:
        raise ApiError(400, "This discount code has expired.")
    if subtotal < row["min_subtotal_naira"]:
        raise ApiError(400, f"Spend ₦{row['min_subtotal_naira']:,} to use this code.")
    if row["max_uses"] is not None and row["uses_count"] >= row["max_uses"]:
        raise ApiError(400, "This discount code has been fully used.")
    if row["one_use_per_customer"]:
        used = conn.execute(
            "select 1 from discount_redemptions where code = %s and lower(email) = lower(%s) limit 1",
            (code, email),
        ).fetchone()
        if used:
            raise ApiError(400, "You have already used this discount code.")

    discount = 0
    free_delivery = False
    if row["type"] == "percent":
        discount = min(subtotal, subtotal * row["value"] // 100)
    elif row["type"] == "fixed":
        discount = min(subtotal, row["value"])
    elif row["type"] == "free_delivery":
        free_delivery = True
    return {
        "code": code,
        "discount": int(discount),
        "free_delivery": free_delivery,
        "delivery_discount": delivery_fee if free_delivery else 0,
        "label": row["label"],
    }


def build_quote(
    conn: Connection,
    items: list[dict],
    delivery_type: str,
    address: dict | None,
    discount_code: str | None,
    email: str,
) -> Quote:
    if not items:
        raise ApiError(400, "Your bag is empty.")
    if len(items) > MAX_LINES:
        raise ApiError(400, "Too many different items in one order.")
    if delivery_type not in ("pickup", "delivery"):
        raise ApiError(400, "Choose pickup or delivery.")

    address = address or {}
    if delivery_type == "delivery":
        for field_name, label in (("street", "Street address"), ("city", "City"), ("state", "State")):
            if not (address.get(field_name) or "").strip():
                raise ApiError(400, f"{label} is required for delivery.")

    product_ids = []
    for item in items:
        pid = _parse_uuid(item.get("productId"))
        if not pid:
            raise ApiError(400, "One of the items in your bag no longer exists.")
        qty = item.get("quantity")
        if not isinstance(qty, int) or qty < 1 or qty > MAX_QTY_PER_LINE:
            raise ApiError(400, f"Quantity must be between 1 and {MAX_QTY_PER_LINE}.")
        product_ids.append(pid)

    products = {
        str(r["id"]): r
        for r in conn.execute(
            "select * from products where id = any(%s::uuid[]) and visible = true",
            (product_ids,),
        ).fetchall()
    }
    option_ids = [i["variantId"] for i in items if i.get("variantId")]
    option_rows = {
        r["id"]: r
        for r in conn.execute(
            "select * from product_option_variants where id = any(%s)", (option_ids,)
        ).fetchall()
    } if option_ids else {}
    simple_rows = conn.execute(
        "select product_id, label, stock from product_simple_variants where product_id = any(%s::uuid[])",
        (product_ids,),
    ).fetchall()
    simple_by_product: dict[str, dict[str, int]] = {}
    for r in simple_rows:
        simple_by_product.setdefault(str(r["product_id"]), {})[r["label"]] = r["stock"]

    quote = Quote()
    for item in items:
        pid = _parse_uuid(item["productId"])
        product = products.get(pid)
        if not product:
            raise ApiError(400, "One of the items in your bag is no longer available.")
        name = product["name"]
        qty = item["quantity"]
        if product["sold_out"] or not product["in_stock"]:
            raise ApiError(409, f"{name} is sold out.")

        unit_price = product["price_naira"]
        stock: int | None = None
        label = (item.get("variant") or "").strip()
        variant_id = item.get("variantId")
        if variant_id:
            ov = option_rows.get(variant_id)
            if not ov or str(ov["product_id"]) != pid:
                raise ApiError(400, f"Choose a valid option for {name}.")
            if ov["price_naira"] is not None:
                unit_price = ov["price_naira"]
            stock = ov["stock"]
            label = " / ".join(str(v) for v in (ov["options"] or {}).values())
        elif pid in simple_by_product:
            if label not in simple_by_product[pid]:
                raise ApiError(400, f"Choose a valid option for {name}.")
            stock = simple_by_product[pid][label]

        if stock is not None:
            if stock <= 0:
                raise ApiError(409, f"{name} ({label}) is out of stock.")
            if qty > stock:
                raise ApiError(409, f"Only {stock} left in stock for {name}.")

        line_total = unit_price * qty
        quote.subtotal += line_total
        quote.weight_grams += product["weight_grams"] * qty
        quote.lines.append(
            {
                "product_id": pid,
                "product_name": name,
                "variant_label": label,
                "quantity": qty,
                "unit_price_naira": unit_price,
                "line_total_naira": line_total,
                "image_url": (product["images"] or [None])[0],
                "option_variant_id": variant_id,
                "stock": stock,
            }
        )

    if delivery_type == "pickup":
        pickup = load_pickup(conn)
        quote.zone_id, quote.zone_name, quote.delivery_fee = pickup["id"], pickup["name"], 0
    else:
        location = match_location(load_active_locations(conn), address.get("city"), address.get("state"))
        if location is None:
            raise ApiError(400, f"We do not deliver to {address.get('state') or 'this address'} yet. "
                                "Choose pickup or another address.")
        quote.zone_id = str(location["id"])
        quote.zone_name = location["name"]
        quote.delivery_fee = fee_for_weight(location, quote.weight_grams)

    if discount_code and discount_code.strip():
        promo = evaluate_promo(conn, discount_code, quote.subtotal, quote.delivery_fee, email)
        quote.discount = promo["discount"]
        quote.discount_code = promo["code"]
        quote.free_delivery = promo["free_delivery"]
        quote.delivery_discount = promo["delivery_discount"]

    base = quote.subtotal - quote.discount + (quote.delivery_fee - quote.delivery_discount)
    cfg = load_settings(conn)
    quote.paystack_fee = paystack_fee(base, cfg)
    quote.total = base + quote.paystack_fee
    return quote

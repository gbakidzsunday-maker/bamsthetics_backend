"""Product rows -> the JSON shape the frontend expects."""
from __future__ import annotations

from psycopg import Connection



def _group_by(rows, key):
    out: dict = {}
    for r in rows:
        out.setdefault(str(r[key]), []).append(r)
    return out


def serialize_products(conn: Connection, rows: list[dict]) -> list[dict]:
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    cats = conn.execute(
        """select pc.product_id, c.slug from product_categories pc
           join categories c on c.id = pc.category_id
           where pc.product_id = any(%s) order by c.sort_order, c.slug""",
        (ids,),
    ).fetchall()
    simple = conn.execute(
        "select product_id, label, stock from product_simple_variants where product_id = any(%s) order by label",
        (ids,),
    ).fetchall()
    groups = conn.execute(
        "select product_id, name, option_values, position from product_option_groups where product_id = any(%s) order by position",
        (ids,),
    ).fetchall()
    options = conn.execute(
        "select id, product_id, options, price_naira, stock, image_url from product_option_variants where product_id = any(%s)",
        (ids,),
    ).fetchall()

    cats_by = _group_by(cats, "product_id")
    simple_by = _group_by(simple, "product_id")
    groups_by = _group_by(groups, "product_id")
    options_by = _group_by(options, "product_id")

    out = []
    for r in rows:
        pid = str(r["id"])
        slugs = [c["slug"] for c in cats_by.get(pid, [])]
        images = list(r["images"] or [])
        simple_rows = simple_by.get(pid, [])
        option_rows = options_by.get(pid, [])
        stock_total = None
        if simple_rows:
            stock_total = sum(s["stock"] for s in simple_rows)
        elif option_rows:
            stock_total = sum(o["stock"] for o in option_rows)
        out.append(
            {
                "id": pid,
                "name": r["name"],
                "categorySlug": slugs[0] if slugs else "",
                "categories": slugs,
                "priceNaira": r["price_naira"],
                "image": images[0] if images else "",
                "images": images,
                "secondaryImage": images[1] if len(images) > 1 else "",
                "shortNote": r["short_note"],
                "description": r["description"],
                "variants": [s["label"] for s in simple_rows],
                "variantStock": {s["label"]: s["stock"] for s in simple_rows},
                "variantLabel": r["variant_label"],
                "options": [
                    {"name": g["name"], "values": list(g["option_values"])}
                    for g in groups_by.get(pid, [])
                ],
                "optionVariants": [
                    {
                        "id": o["id"],
                        "options": o["options"],
                        "priceNaira": o["price_naira"],
                        "stock": o["stock"],
                        "image": o["image_url"] or "",
                    }
                    for o in option_rows
                ],
                "stock": stock_total,
                "soldOut": bool(r["sold_out"]),
                "inStock": bool(r["in_stock"]),
                "statusNote": r["status_note"],
                "dimensions": r["dimensions"] or "",
                "weightGrams": r["weight_grams"],
                "featured": bool(r["featured"]),
                "visible": bool(r["visible"]),
                "ratingAverage": float(r["rating_average"]),
                "ratingCount": r["rating_count"],
                "createdAt": r["created_at"].isoformat(),
            }
        )
    return out


def serialize_category(row: dict, product_count: int = 0) -> dict:
    return {
        "id": str(row["id"]),
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"],
        "image": row["image_url"] or "",
        "visible": bool(row["visible"]),
        "showWhenEmpty": bool(row["show_when_empty"]),
        "sortOrder": row["sort_order"],
        "productCount": product_count,
    }


def _customer_timeline(conn: Connection, order: dict) -> list[dict]:
    """The four steps the customer sees, dated from the status history where known."""
    hist = conn.execute(
        "select to_status, created_at from order_status_history where order_id = %s order by created_at",
        (order["id"],),
    ).fetchall()
    first_at = {}
    for h in hist:
        first_at.setdefault(h["to_status"], h["created_at"].isoformat())
    status = order["status"]
    steps = [
        ("Paid", ["Paid", "Processing", "Shipped", "Ready for pickup", "Delivered"]),
        ("Processing", ["Processing", "Shipped", "Ready for pickup", "Delivered"]),
        ("Shipped", ["Shipped", "Ready for pickup", "Delivered"]),
        ("Delivered", ["Delivered"]),
    ]
    out = []
    for label, done_statuses in steps:
        completed = status in done_statuses
        date = first_at.get(label) or (order["created_at"].isoformat() if label == "Paid" else None)
        out.append({"label": label, "completed": completed, "date": date if completed else None})
    return out


def serialize_order(conn: Connection, order: dict) -> dict:
    items = conn.execute(
        "select * from order_items where order_id = %s order by product_name", (order["id"],)
    ).fetchall()
    return {
        "id": str(order["id"]),
        "orderNumber": order["order_number"],
        "reference": order["reference"],
        "userId": str(order["customer_id"]) if order["customer_id"] else None,
        "paystackVerified": bool(order["paystack_verified"]),
        "status": order["status"],
        "customerName": order["customer_name"],
        "email": order["email"],
        "phone": order["phone"],
        "recipientName": order["recipient_name"] or "",
        "recipientPhone": order["recipient_phone"] or "",
        "deliveryType": order["delivery_type"],
        "deliveryZone": order["delivery_zone_name"],
        "deliveryZoneName": order["delivery_zone_name"],
        "address": order["address"],
        "note": order["note"],
        "subtotalNaira": order["subtotal_naira"],
        "discountCode": order["discount_code"],
        "discountNaira": order["discount_naira"],
        "deliveryFeeNaira": order["delivery_fee_naira"],
        "paystackFeeNaira": order["paystack_fee_naira"],
        "totalNaira": order["total_naira"],
        "refundedNaira": order["refunded_naira"],
        "shippingWeightGrams": order["shipping_weight_grams"],
        "channel": order["channel"],
        "shippingCourier": order["shipping_courier"] or "",
        "trackingNote": order["tracking_note"] or "",
        "shippingDetails": {
            "courier": order["shipping_courier"] or "",
            "trackingNote": order["tracking_note"] or "",
            "shippedAt": order["shipped_at"].isoformat() if order["shipped_at"] else None,
            "deliveredAt": order["delivered_at"].isoformat() if order["delivered_at"] else None,
        },
        "timeline": _customer_timeline(conn, order),
        "cancelRequested": bool(order["cancel_requested"]),
        "createdAt": order["created_at"].isoformat(),
        "items": [
            {
                "productId": str(i["product_id"]) if i["product_id"] else "",
                "name": i["product_name"],
                "variant": i["variant_label"],
                "productName": i["product_name"],
                "variantLabel": i["variant_label"],
                "quantity": i["quantity"],
                "unitPriceNaira": i["unit_price_naira"],
                "lineTotalNaira": i["line_total_naira"],
                "image": i["image_url"] or "",
            }
            for i in items
        ],
    }


def _email_status(conn: Connection, order_id) -> list[dict]:
    rows = conn.execute(
        """select kind, delivery_status, attempts, sent_at, subject, body_text from email_log
           where order_id = %s order by sent_at desc limit 30""",
        (order_id,),
    ).fetchall()
    return [
        {
            "status": r["kind"] or "",
            "deliveryStatus": r["delivery_status"],
            "attempts": r["attempts"],
            "sentAt": r["sent_at"].isoformat(),
            "subject": r["subject"],
            "message": r["body_text"] or "",
        }
        for r in rows
    ]


def serialize_order_admin(conn: Connection, order: dict) -> dict:
    """Everything the admin order screens need. Never send this shape to customers:
    it includes private notes and the internal email log."""
    base = serialize_order(conn, order)
    history = conn.execute(
        """select h.*, exists (
               select 1 from email_log e where e.order_id = h.order_id
                 and e.kind = 'status_update' and e.sent_at >= h.created_at) as email_sent
           from order_status_history h where h.order_id = %s order by h.created_at""",
        (order["id"],),
    ).fetchall()
    notes = conn.execute(
        "select * from order_private_notes where order_id = %s order by created_at", (order["id"],)
    ).fetchall()
    base["statusHistory"] = [
        {
            "id": str(h["id"]),
            "fromStatus": h["from_status"] or "",
            "toStatus": h["to_status"],
            "changedBy": h["changed_by"],
            "reason": h["reason"] or "",
            "publicMessage": h["public_message"] or "",
            "emailSent": bool(h["email_sent"]),
            "createdAt": h["created_at"].isoformat(),
        }
        for h in history
    ]
    base["privateNotes"] = [
        {"id": str(n["id"]), "author": n["author"], "text": n["text"], "createdAt": n["created_at"].isoformat()}
        for n in notes
    ]
    base["shippingDetails"] = {
        "courier": order["shipping_courier"] or "",
        "trackingNote": order["tracking_note"] or "",
        "shippedAt": order["shipped_at"].isoformat() if order["shipped_at"] else None,
        "deliveredAt": order["delivered_at"].isoformat() if order["delivered_at"] else None,
    }
    base["emailLog"] = _email_status(conn, order["id"])
    return base

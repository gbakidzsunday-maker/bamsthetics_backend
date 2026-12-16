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
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"],
        "image": row["image_url"] or "",
        "visible": bool(row["visible"]),
        "showWhenEmpty": bool(row["show_when_empty"]),
        "sortOrder": row["sort_order"],
        "productCount": product_count,
    }


def serialize_order(conn: Connection, order: dict) -> dict:
    items = conn.execute(
        "select * from order_items where order_id = %s order by product_name", (order["id"],)
    ).fetchall()
    return {
        "id": str(order["id"]),
        "orderNumber": order["order_number"],
        "status": order["status"],
        "customerName": order["customer_name"],
        "email": order["email"],
        "phone": order["phone"],
        "recipientName": order["recipient_name"] or "",
        "recipientPhone": order["recipient_phone"] or "",
        "deliveryType": order["delivery_type"],
        "deliveryZone": order["delivery_zone_name"],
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
        "cancelRequested": bool(order["cancel_requested"]),
        "createdAt": order["created_at"].isoformat(),
        "items": [
            {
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

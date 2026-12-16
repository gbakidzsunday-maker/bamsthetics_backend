"""Admin management: uploads, products, categories, orders, newsletter, discounts, activity."""
import uuid

from fastapi import APIRouter, Depends, File, Form, UploadFile
from psycopg import Connection
from psycopg import errors as pg_errors

from app.config import get_settings
from app.deps import get_admin, get_db, get_mailer, get_storage
from app.emails import deliver, status_update
from app.errors import ApiError
from app.images import inspect_image
from app.schemas import CategoryIn, OrderStatusIn, ProductIn, ORDER_STATUSES
from app.services.catalog import serialize_category, serialize_order, serialize_products
from app.services.pricing import _parse_uuid
from app.storage import Storage

router = APIRouter(prefix="/admin")
UPLOAD_FOLDERS = {"products", "categories", "variants"}
MIN_SIDE = 400


def _audit(conn: Connection, admin: dict, action: str, detail: str = "") -> None:
    conn.execute("insert into activity_log (actor, action, detail) values (%s, %s, %s)",
                 (admin["email"], action, detail[:500]))


def _check_store_url(url: str, storage: Storage) -> None:
    if url and not url.startswith(storage.public_prefix(get_settings().supabase_bucket_store)):
        raise ApiError(400, "Images must be uploaded through the admin photo uploader.")


def _path_from_url(url: str, storage: Storage) -> str | None:
    prefix = storage.public_prefix(get_settings().supabase_bucket_store)
    return url[len(prefix):] if url and url.startswith(prefix) else None


# ---------- uploads ----------

@router.post("/uploads/images", status_code=201)
async def upload_image(file: UploadFile = File(...), folder: str = Form(...),
                       admin: dict = Depends(get_admin), storage: Storage = Depends(get_storage)):
    if folder not in UPLOAD_FOLDERS:
        raise ApiError(400, "Unknown upload folder.")
    limit_bytes = get_settings().max_upload_bytes
    raw = await file.read(limit_bytes + 1)
    if len(raw) > limit_bytes:
        raise ApiError(413, f"Each image must be {get_settings().max_upload_mb} MB or smaller.")
    if not raw:
        raise ApiError(400, "The file is empty.")
    clean, ext, mime = inspect_image(raw, min_side=MIN_SIDE)
    path = f"{folder}/{uuid.uuid4().hex}.{ext}"
    url = storage.upload(get_settings().supabase_bucket_store, path, clean, mime)
    return {"url": url}


# ---------- products ----------

def _resolve_category_ids(conn: Connection, slugs: list[str]) -> list:
    if not slugs:
        return []
    rows = conn.execute("select id, slug from categories where slug = any(%s)", (list(set(slugs)),)).fetchall()
    found = {r["slug"]: r["id"] for r in rows}
    missing = [s for s in slugs if s not in found]
    if missing:
        raise ApiError(400, f"Unknown category: {missing[0]}")
    return [found[s] for s in slugs]


def _save_product(conn: Connection, storage: Storage, product_id, body: ProductIn) -> str:
    images = body.images or ([body.image] if body.image else [])
    images = [u for u in images if u]
    if not images:
        raise ApiError(400, "Add at least one product photo.")
    if len(images) > 8:
        raise ApiError(400, "Add up to 8 photos per product.")
    for url in images:
        _check_store_url(url, storage)
    for ov in body.option_variants:
        _check_store_url(ov.image, storage)
    category_slugs = list(dict.fromkeys(([body.category_slug] if body.category_slug else []) + body.categories))
    category_ids = _resolve_category_ids(conn, category_slugs)

    sold_out = body.sold_out
    if product_id is None:
        row = conn.execute(
            """insert into products (name, short_note, description, price_naira, images, status_note,
                 variant_label, sold_out, in_stock, featured, visible, dimensions, weight_grams)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
            (body.name.strip(), body.short_note, body.description, body.price_naira, images,
             body.status_note, body.variant_label, sold_out, body.in_stock, body.featured,
             body.visible, body.dimensions or None, body.weight_grams),
        ).fetchone()
        product_id = row["id"]
    else:
        cur = conn.execute(
            """update products set name=%s, short_note=%s, description=%s, price_naira=%s, images=%s,
                 status_note=%s, variant_label=%s, sold_out=%s, in_stock=%s, featured=%s, visible=%s,
                 dimensions=%s, weight_grams=%s, updated_at=now() where id=%s""",
            (body.name.strip(), body.short_note, body.description, body.price_naira, images,
             body.status_note, body.variant_label, sold_out, body.in_stock, body.featured,
             body.visible, body.dimensions or None, body.weight_grams, product_id),
        )
        if cur.rowcount != 1:
            raise ApiError(404, "Product not found.")

    conn.execute("delete from product_categories where product_id = %s", (product_id,))
    for cid in category_ids:
        conn.execute("insert into product_categories (product_id, category_id) values (%s, %s)", (product_id, cid))

    conn.execute("delete from product_simple_variants where product_id = %s", (product_id,))
    for label in body.variants:
        conn.execute(
            "insert into product_simple_variants (product_id, label, stock) values (%s, %s, %s)",
            (product_id, label, max(0, body.variant_stock.get(label, 0))),
        )

    conn.execute("delete from product_option_groups where product_id = %s", (product_id,))
    for pos, group in enumerate(body.options):
        conn.execute(
            "insert into product_option_groups (product_id, position, name, option_values) values (%s,%s,%s,%s)",
            (product_id, pos, group.name, group.values),
        )

    conn.execute("delete from product_option_variants where product_id = %s", (product_id,))
    for ov in body.option_variants:
        conn.execute(
            """insert into product_option_variants (id, product_id, options, price_naira, stock, image_url)
               values (%s, %s, %s::jsonb, %s, %s, %s)""",
            (_option_id(product_id, ov.id), product_id, _json(ov.options), ov.price_naira, ov.stock, ov.image or None),
        )
    return str(product_id)


def _option_id(product_id, raw: str) -> str:
    """Option variant ids are unique across products: '<product-id>:<label>'. Idempotent on re-save."""
    prefix = f"{product_id}:"
    return raw if raw.startswith(prefix) else f"{prefix}{raw}"


def _json(obj) -> str:
    import json
    return json.dumps(obj)


def _product_response(conn: Connection, product_id: str) -> dict:
    row = conn.execute("select * from products where id = %s", (product_id,)).fetchone()
    return serialize_products(conn, [row])[0]


@router.get("/products")
def list_products(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    rows = conn.execute("select * from products order by created_at desc").fetchall()
    return {"products": serialize_products(conn, rows)}


@router.post("/products", status_code=201)
def create_product(body: ProductIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db),
                   storage: Storage = Depends(get_storage)):
    pid = _save_product(conn, storage, None, body)
    _audit(conn, admin, "product_created", body.name)
    return {"product": _product_response(conn, pid)}


@router.put("/products/{product_id}")
def update_product(product_id: str, body: ProductIn, admin: dict = Depends(get_admin),
                   conn: Connection = Depends(get_db), storage: Storage = Depends(get_storage)):
    pid = _parse_uuid(product_id)
    if not pid:
        raise ApiError(404, "Product not found.")
    _save_product(conn, storage, pid, body)
    _audit(conn, admin, "product_updated", body.name)
    return {"product": _product_response(conn, pid)}


@router.delete("/products/{product_id}")
def delete_product(product_id: str, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db),
                   storage: Storage = Depends(get_storage)):
    pid = _parse_uuid(product_id)
    row = conn.execute("select images from products where id = %s", (pid,)).fetchone() if pid else None
    if not row:
        raise ApiError(404, "Product not found.")
    conn.execute("delete from products where id = %s", (pid,))
    paths = [p for p in (_path_from_url(u, storage) for u in (row["images"] or [])) if p]
    storage.delete(get_settings().supabase_bucket_store, paths)
    _audit(conn, admin, "product_deleted", product_id)
    return {"ok": True}


# ---------- categories ----------

@router.get("/categories")
def list_categories(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    rows = conn.execute(
        """select c.*, count(pc.product_id) as product_count from categories c
           left join product_categories pc on pc.category_id = c.id
           group by c.id order by c.sort_order, c.name"""
    ).fetchall()
    return {"categories": [serialize_category(r, int(r["product_count"])) for r in rows]}


@router.post("/categories", status_code=201)
def create_category(body: CategoryIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db),
                    storage: Storage = Depends(get_storage)):
    _check_store_url(body.image, storage)
    try:
        row = conn.execute(
            """insert into categories (slug, name, description, image_url, visible, show_when_empty, sort_order)
               values (%s,%s,%s,%s,%s,%s,%s) returning *""",
            (body.slug, body.name, body.description, body.image or None, body.visible,
             body.show_when_empty, body.sort_order),
        ).fetchone()
    except pg_errors.UniqueViolation as exc:
        raise ApiError(409, "A category with this name already exists.") from exc
    _audit(conn, admin, "category_created", body.slug)
    return {"category": serialize_category(row)}


@router.put("/categories/{slug}")
def update_category(slug: str, body: CategoryIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db),
                    storage: Storage = Depends(get_storage)):
    _check_store_url(body.image, storage)
    row = conn.execute(
        """update categories set slug=%s, name=%s, description=%s, image_url=%s, visible=%s,
             show_when_empty=%s, sort_order=%s where slug=%s returning *""",
        (body.slug, body.name, body.description, body.image or None, body.visible,
         body.show_when_empty, body.sort_order, slug),
    ).fetchone()
    if not row:
        raise ApiError(404, "Category not found.")
    _audit(conn, admin, "category_updated", body.slug)
    return {"category": serialize_category(row)}


@router.delete("/categories/{slug}")
def delete_category(slug: str, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    cur = conn.execute("delete from categories where slug = %s", (slug,))
    if cur.rowcount != 1:
        raise ApiError(404, "Category not found.")
    _audit(conn, admin, "category_deleted", slug)
    return {"ok": True}


# ---------- orders ----------

@router.get("/orders")
def list_orders(status: str | None = None, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    if status:
        rows = conn.execute("select * from orders where status = %s order by created_at desc limit 300", (status,)).fetchall()
    else:
        rows = conn.execute("select * from orders order by created_at desc limit 300").fetchall()
    return {"orders": [serialize_order(conn, r) for r in rows]}


@router.post("/orders/{order_number}/status")
def change_status(order_number: str, body: OrderStatusIn, admin: dict = Depends(get_admin),
                  conn: Connection = Depends(get_db), mailer=Depends(get_mailer)):
    if body.status not in ORDER_STATUSES:
        raise ApiError(400, "Unknown order status.")
    order = conn.execute("select * from orders where order_number = %s", (order_number,)).fetchone()
    if not order:
        raise ApiError(404, "Order not found.")
    if order["status"] == body.status:
        return {"order": serialize_order(conn, order)}
    conn.execute("update orders set status = %s, cancel_requested = false, updated_at = now() where id = %s",
                 (body.status, order["id"]))
    if body.status == "Shipped":
        conn.execute("update orders set shipped_at = now() where id = %s", (order["id"],))
    if body.status == "Delivered":
        conn.execute("update orders set delivered_at = now() where id = %s", (order["id"],))
    conn.execute(
        """insert into order_status_history (order_id, from_status, to_status, changed_by, reason, public_message)
           values (%s, %s, %s, %s, %s, %s)""",
        (order["id"], order["status"], body.status, admin["email"], body.reason or None, body.public_message or None),
    )
    if body.public_message or body.status in ("Shipped", "Delivered", "Ready for pickup", "Cancelled", "Refunded"):
        cust = conn.execute("select notify_order_updates from customers where id = %s", (order["customer_id"],)).fetchone() \
            if order["customer_id"] else None
        if cust is None or cust["notify_order_updates"]:
            subject, text, html = status_update(order["order_number"], body.status, body.public_message)
            deliver(conn, mailer, to=order["email"], subject=subject, text=text, html=html,
                    kind="status_update", order_id=order["id"])
    _audit(conn, admin, "order_status", f"{order_number} -> {body.status}")
    order = conn.execute("select * from orders where id = %s", (order["id"],)).fetchone()
    return {"order": serialize_order(conn, order)}


# ---------- newsletter, discounts, activity ----------

@router.get("/newsletter")
def newsletter(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    rows = conn.execute(
        "select email, created_at from newsletter_subscribers where unsubscribed = false order by created_at desc"
    ).fetchall()
    return {"subscribers": [{"email": r["email"], "subscribedAt": r["created_at"].isoformat()} for r in rows]}


@router.get("/discounts")
def list_discounts(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    rows = conn.execute("select * from discount_codes order by created_at desc").fetchall()
    return {"discounts": [_discount_json(r) for r in rows]}


def _discount_json(r: dict) -> dict:
    return {
        "code": r["code"], "type": r["type"], "value": r["value"],
        "minSubtotalNaira": r["min_subtotal_naira"], "label": r["label"],
        "active": bool(r["active"]), "maxUses": r["max_uses"],
        "oneUsePerCustomer": bool(r["one_use_per_customer"]), "usesCount": r["uses_count"],
        "startsAt": r["starts_at"].isoformat() if r["starts_at"] else None,
        "endsAt": r["ends_at"].isoformat() if r["ends_at"] else None,
    }


@router.get("/activity")
def activity(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    rows = conn.execute("select * from activity_log order by created_at desc limit 100").fetchall()
    return {"activity": [
        {"actor": r["actor"], "action": r["action"], "detail": r["detail"] or "", "at": r["created_at"].isoformat()}
        for r in rows
    ]}

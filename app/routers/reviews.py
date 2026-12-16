"""Product reviews: customers post after delivery; admins approve, hide or reply."""
from fastapi import APIRouter, Depends
from psycopg import Connection

from app.config import get_settings
from app.deps import get_admin, get_db, get_mailer
from app.emails import deliver
from app.errors import ApiError
from app.ratelimit import limit
from app.schemas import ReviewIn, ReviewModerationIn
from app.services.pricing import _parse_uuid

router = APIRouter()


def _review_json(r: dict) -> dict:
    return {
        "id": str(r["id"]),
        "productId": str(r["product_id"]),
        "productName": r.get("product_name", ""),
        "orderNumber": r["order_number"] or "",
        "authorName": r["author_name"],
        "rating": r["rating"],
        "text": r["text"],
        "photos": list(r["photos"] or []),
        "status": r["status"],
        "reply": r["reply"] or "",
        "createdAt": r["created_at"].isoformat(),
    }


def refresh_product_rating(conn: Connection, product_id) -> None:
    """Average and count come from approved reviews only."""
    row = conn.execute(
        "select coalesce(avg(rating), 0) as avg, count(*) as n from reviews where product_id = %s and status = 'Approved'",
        (product_id,),
    ).fetchone()
    conn.execute(
        "update products set rating_average = %s, rating_count = %s where id = %s",
        (round(float(row["avg"]), 2), row["n"], product_id),
    )


@router.get("/products/{product_id}/reviews")
def approved_reviews(product_id: str, conn: Connection = Depends(get_db)):
    pid = _parse_uuid(product_id)
    rows = conn.execute(
        "select r.*, p.name as product_name from reviews r join products p on p.id = r.product_id "
        "where r.product_id = %s and r.status = 'Approved' order by r.created_at desc",
        (pid or "00000000-0000-0000-0000-000000000000",),
    ).fetchall()
    return {"reviews": [_review_json(r) for r in rows]}


@router.post("/products/{product_id}/reviews", dependencies=[Depends(limit("reviews", 10, 3600))], status_code=201)
def post_review(product_id: str, body: ReviewIn, conn: Connection = Depends(get_db), mailer=Depends(get_mailer)):
    pid = _parse_uuid(product_id)
    product = conn.execute("select id, name from products where id = %s and visible = true",
                           (pid or "00000000-0000-0000-0000-000000000000",)).fetchone()
    if not product:
        raise ApiError(404, "Product not found.")
    eligible = conn.execute(
        """select o.id from orders o join order_items oi on oi.order_id = o.id
           where o.order_number = %s and lower(o.email) = lower(%s)
             and o.status = 'Delivered' and oi.product_id = %s limit 1""",
        (body.order_number.strip(), body.email, pid),
    ).fetchone()
    if not eligible:
        raise ApiError(403, "Reviews are open to customers with a delivered order for this product.")
    already = conn.execute(
        "select 1 from reviews where order_number = %s and product_id = %s",
        (body.order_number.strip(), pid),
    ).fetchone()
    if already:
        raise ApiError(409, "You have already reviewed this product for this order.")
    row = conn.execute(
        """insert into reviews (product_id, order_number, author_name, rating, text, photos, status)
           values (%s, %s, %s, %s, %s, %s, 'Pending') returning *""",
        (pid, body.order_number.strip(), body.author_name.strip(), body.rating, body.text.strip(), body.photos),
    ).fetchone()
    store_email = get_settings().store_notify_email
    if store_email:
        deliver(conn, mailer, to=store_email, subject=f"New review for {product['name']}",
                text=f"{body.author_name} rated it {body.rating}/5.\n\n{body.text}\n\nModerate it in the admin area.",
                kind="admin_review")
    row = dict(row, product_name=product["name"])
    return {"review": _review_json(row), "message": "Thank you. Your review will appear once it is approved."}


# ---------- admin ----------

@router.get("/admin/reviews")
def admin_reviews(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    rows = conn.execute(
        "select r.*, p.name as product_name from reviews r join products p on p.id = r.product_id order by r.created_at desc"
    ).fetchall()
    return {"reviews": [_review_json(r) for r in rows]}


@router.put("/admin/reviews/{review_id}")
def moderate_review(review_id: str, body: ReviewModerationIn, admin: dict = Depends(get_admin),
                    conn: Connection = Depends(get_db)):
    rid = _parse_uuid(review_id)
    row = conn.execute("select * from reviews where id = %s", (rid or "00000000-0000-0000-0000-000000000000",)).fetchone()
    if not row:
        raise ApiError(404, "Review not found.")
    conn.execute(
        "update reviews set status = %s, reply = coalesce(%s, reply) where id = %s",
        (body.status, body.reply, rid),
    )
    refresh_product_rating(conn, row["product_id"])
    conn.execute("insert into activity_log (actor, action, detail) values (%s, 'review_moderated', %s)",
                 (admin["email"], f"{review_id} -> {body.status}"))
    row = conn.execute("select r.*, p.name as product_name from reviews r join products p on p.id = r.product_id where r.id = %s",
                       (rid,)).fetchone()
    return {"review": _review_json(row)}

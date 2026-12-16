"""Public store endpoints: settings, categories, products, newsletter."""
from fastapi import APIRouter, Depends
from psycopg import Connection

from app.deps import get_db
from app.errors import ApiError
from app.ratelimit import limit
from app.schemas import EmailIn
from app.services.catalog import serialize_category, serialize_products
from app.services.pricing import load_settings

router = APIRouter()


@router.get("/health")
def health():
    return {"ok": True}


@router.get("/store-config")
def store_config(conn: Connection = Depends(get_db)):
    return {"settings": load_settings(conn)}


@router.get("/categories")
def categories(conn: Connection = Depends(get_db)):
    rows = conn.execute(
        """select c.*, count(pc.product_id) filter (where p.visible) as product_count
           from categories c
           left join product_categories pc on pc.category_id = c.id
           left join products p on p.id = pc.product_id
           where c.visible = true
           group by c.id order by c.sort_order, c.name"""
    ).fetchall()
    return {"categories": [serialize_category(r, int(r["product_count"])) for r in rows]}


def _visible_products(conn: Connection, where: str = "", params: tuple = (), order: str = "p.created_at desc", limit_n: int | None = None):
    sql = f"select p.* from products p where p.visible = true {where} order by {order}"
    if limit_n:
        sql += " limit %s"
        params = params + (limit_n,)
    rows = conn.execute(sql, params).fetchall()
    return {"products": serialize_products(conn, rows)}


@router.get("/products")
def products(category: str | None = None, conn: Connection = Depends(get_db)):
    if category:
        return _visible_products(
            conn,
            "and exists (select 1 from product_categories pc join categories c on c.id = pc.category_id "
            "where pc.product_id = p.id and c.slug = %s)",
            (category,),
        )
    return _visible_products(conn)


@router.get("/products/new")
def new_products(count: int = 4, conn: Connection = Depends(get_db)):
    return _visible_products(conn, limit_n=max(1, min(count, 24)))


@router.get("/products/bestsellers")
def bestsellers(count: int = 4, conn: Connection = Depends(get_db)):
    return _visible_products(
        conn, "and (p.featured or p.status_note = 'Best Seller')",
        order="p.rating_count desc, p.created_at desc", limit_n=max(1, min(count, 24)),
    )


@router.get("/products/random")
def random_products(count: int = 4, conn: Connection = Depends(get_db)):
    return _visible_products(conn, order="random()", limit_n=max(1, min(count, 24)))


@router.get("/products/{product_id}")
def product_detail(product_id: str, conn: Connection = Depends(get_db)):
    from app.services.pricing import _parse_uuid

    pid = _parse_uuid(product_id)
    row = conn.execute("select * from products where id = %s and visible = true", (pid,)).fetchone() if pid else None
    if not row:
        raise ApiError(404, "Product not found.")
    return {"product": serialize_products(conn, [row])[0]}


@router.post("/newsletter", dependencies=[Depends(limit("newsletter", 10, 3600))])
def subscribe(body: EmailIn, conn: Connection = Depends(get_db)):
    row = conn.execute(
        """insert into newsletter_subscribers (email) values (%s)
           on conflict (email) do update set unsubscribed = false
           returning email""",
        (body.email,),
    ).fetchone()
    return {
        "subscribed": True,
        "message": "You're on the list.",
        "welcomeCode": "WELCOME10",
        "email": row["email"],
    }

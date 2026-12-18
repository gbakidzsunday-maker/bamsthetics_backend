"""Public store endpoints: settings, categories, products, newsletter."""
from fastapi import APIRouter, Depends, Query
from psycopg import Connection

from app.deps import get_db
from app.errors import ApiError
from app.ratelimit import limit
from app.schemas import EmailIn
from app.services.catalog import serialize_category, serialize_products
from app.services.pricing import load_settings
from app.services.search import search_categories, search_products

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


@router.get("/products/search")
def search(
    q: str | None = None,
    category: str | None = None,
    sort: str = "featured",
    page: int = Query(1, ge=1, le=10_000),
    limit: int = Query(12, ge=1, le=48),
    minPrice: int | None = Query(None, ge=0),
    maxPrice: int | None = Query(None, ge=0),
    inStock: bool = False,
    conn: Connection = Depends(get_db),
):
    rows, total = search_products(conn, q=q, category_slug=category, sort=sort, page=page, limit=limit,
                                  min_price=minPrice, max_price=maxPrice, in_stock=inStock)
    cats = search_categories(conn, q)
    return {
        "products": serialize_products(conn, rows),
        "total": total,
        "hasMore": page * limit < total,
        "categories": [serialize_category(c, int(c["product_count"])) for c in cats],
    }


@router.get("/categories/{slug}/products")
def category_products(
    slug: str,
    sort: str = "featured",
    page: int = Query(1, ge=1, le=10_000),
    limit: int = Query(12, ge=1, le=48),
    minPrice: int | None = Query(None, ge=0),
    maxPrice: int | None = Query(None, ge=0),
    inStock: bool = False,
    conn: Connection = Depends(get_db),
):
    cat = conn.execute(
        """select c.*, (select count(*) from product_categories pc join products p on p.id = pc.product_id
                        where pc.category_id = c.id and p.visible) as product_count
           from categories c where c.slug = %s and c.visible = true""",
        (slug,),
    ).fetchone()
    if not cat:
        raise ApiError(404, "Category not found.")
    rows, total = search_products(conn, category_slug=slug, sort=sort, page=page, limit=limit,
                                  min_price=minPrice, max_price=maxPrice, in_stock=inStock)
    return {
        "category": serialize_category(cat, int(cat["product_count"])),
        "products": serialize_products(conn, rows),
        "total": total,
        "hasMore": page * limit < total,
    }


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

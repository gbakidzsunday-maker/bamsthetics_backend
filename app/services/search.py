"""Shop search and filtering, shared by the grid, header search and category pages."""
from __future__ import annotations

from psycopg import Connection

SORTS = {
    "featured": "p.featured desc, p.created_at desc",
    "newest": "p.created_at desc",
    "bestsellers": "p.rating_count desc, p.rating_average desc, p.created_at desc",
    "price_asc": "p.price_naira asc, p.created_at desc",
    "price_desc": "p.price_naira desc, p.created_at desc",
}


def search_products(
    conn: Connection,
    *,
    q: str | None = None,
    category_slug: str | None = None,
    sort: str = "featured",
    page: int = 1,
    limit: int = 12,
    min_price: int | None = None,
    max_price: int | None = None,
    in_stock: bool = False,
) -> tuple[list[dict], int]:
    where = ["p.visible = true"]
    params: list = []
    if q and q.strip():
        where.append("(p.name ilike %s or p.short_note ilike %s)")
        needle = f"%{q.strip()}%"
        params += [needle, needle]
    if category_slug:
        where.append(
            "exists (select 1 from product_categories pc join categories c on c.id = pc.category_id "
            "where pc.product_id = p.id and c.slug = %s)"
        )
        params.append(category_slug)
    if min_price is not None:
        where.append("p.price_naira >= %s")
        params.append(min_price)
    if max_price is not None:
        where.append("p.price_naira <= %s")
        params.append(max_price)
    if in_stock:
        where.append("(p.in_stock and not p.sold_out)")
    where_sql = " and ".join(where)
    order_sql = SORTS.get(sort, SORTS["featured"])
    total = conn.execute(f"select count(*) as n from products p where {where_sql}", params).fetchone()["n"]
    rows = conn.execute(
        f"select p.* from products p where {where_sql} order by {order_sql} limit %s offset %s",
        params + [limit, (page - 1) * limit],
    ).fetchall()
    return rows, int(total)


def search_categories(conn: Connection, q: str | None, limit: int = 6) -> list[dict]:
    if not q or not q.strip():
        return []
    needle = f"%{q.strip()}%"
    return conn.execute(
        """select c.*, (select count(*) from product_categories pc join products p on p.id = pc.product_id
                        where pc.category_id = c.id and p.visible) as product_count
           from categories c where c.visible and (c.name ilike %s or c.slug ilike %s)
           order by c.sort_order, c.name limit %s""",
        (needle, needle, limit),
    ).fetchall()

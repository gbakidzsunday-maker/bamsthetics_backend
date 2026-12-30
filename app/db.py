"""Postgres connection pool (psycopg 3) for Supabase."""
from collections.abc import Iterator

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def make_pool(database_url: str, max_size: int = 10) -> ConnectionPool:
    return ConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=max_size,
        open=False,
        # Supabase's transaction pooler (port 6543) does not support server-side prepared
        # statements, so psycopg must not create them. Harmless on direct and session connections.
        kwargs={"row_factory": dict_row, "prepare_threshold": None},
    )


def run_migrations(pool: ConnectionPool, path: str) -> None:
    """Apply a SQL file. Used by tests and the setup script; the file is idempotent."""
    with open(path, encoding="utf-8") as fh:
        sql = fh.read()
    with pool.connection() as conn:
        conn.execute(sql)


def truncate_all(conn: Connection) -> None:
    """Test helper: wipe every business table but keep the seeded zones/settings."""
    conn.execute(
        """
        truncate table
          activity_log, complaint_messages, complaints, reviews, transactions, order_private_notes,
          email_log, order_status_history, order_items, orders, discount_redemptions,
          newsletter_subscribers, product_option_variants, product_option_groups,
          product_simple_variants, product_categories, products, categories, shipping_rate_bands,
          shipping_locations,
          wishlist_items, password_reset_tokens, sessions, admin_2fa_challenges,
          admins, customer_addresses, customers
        restart identity cascade
        """
    )
    conn.execute("delete from discount_codes where code <> 'WELCOME10'")
    conn.execute("update discount_codes set uses_count = 0, active = true where code = 'WELCOME10'")
    reset_seed_data(conn)


SEED_SETTINGS = {
    "customerPaysFee": True, "paystackFeePercent": 0.015, "paystackFeeFlat": 100,
    "paystackFeeFlatWaivedBelow": 2500, "paystackFeeCap": 2000, "lowStockThreshold": 3,
    "returnWindowDays": 3, "refundApprovalDays": 2, "faultReportHours": 48,
    "paystackFeeInfoNote": "This fee is charged by Flutterwave, our payment provider, to process your payment.",
}
SEED_ZONES = [
    ("abeokuta-pickup", "Abeokuta Studio Pickup", "Ibara / Oke-Ilewo, Abeokuta", 0, "Ready same day (Mon–Sat)", False),
]
SEED_LOCATIONS = [
    # id, name, area, eta, states, cities, catch_all, priority, flat fee
    ("a0000000-0000-0000-0000-000000000001", "Within Abeokuta", "All Abeokuta neighbourhoods", "Same day or next morning", [], ["abeokuta"], False, 10, 1500),
    ("a0000000-0000-0000-0000-000000000002", "Ogun State Express", "Sagamu, Ijebu-Ode, Ota & Ifo", "1–2 working days", ["ogun"], [], False, 50, 2500),
    ("a0000000-0000-0000-0000-000000000003", "Lagos & Ibadan", "Lagos and Oyo State", "2–3 working days", ["lagos", "oyo"], [], False, 50, 3500),
    ("a0000000-0000-0000-0000-000000000004", "Nationwide Waybill", "Rest of Nigeria", "3–5 working days", [], [], True, 900, 4500),
]


def reset_seed_data(conn: Connection) -> None:
    """Put store settings and delivery zones back to the values in the migration."""
    import json

    conn.execute("update store_settings set data = %s::jsonb where id = 1", (json.dumps(SEED_SETTINGS),))
    conn.execute("delete from shipping_locations")  # bands follow by cascade
    for lid, name, area, eta, states, cities, catch_all, priority, fee in SEED_LOCATIONS:
        conn.execute(
            """insert into shipping_locations (id, name, area, eta, states, cities, is_catch_all, priority)
               values (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (lid, name, area, eta, states, cities, catch_all, priority),
        )
        conn.execute(
            "insert into shipping_rate_bands (location_id, position, max_weight_grams, fee_naira) values (%s, 0, null, %s)",
            (lid, fee),
        )
    for zone_id, name, area, fee, eta, requires in SEED_ZONES:
        conn.execute(
            """insert into delivery_zones (id, name, area, fee_naira, eta, requires_address)
               values (%s, %s, %s, %s, %s, %s)
               on conflict (id) do update set name = excluded.name, area = excluded.area,
                 fee_naira = excluded.fee_naira, eta = excluded.eta, requires_address = excluded.requires_address""",
            (zone_id, name, area, fee, eta, requires),
        )


def get_connection(pool: ConnectionPool) -> Iterator[Connection]:
    with pool.connection() as conn:
        yield conn

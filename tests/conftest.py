"""Test setup.

Tests run against a real Postgres database (TEST_DATABASE_URL). Paystack, Supabase Storage
and the email sender are replaced with fakes so no test talks to the internet.
"""
import os

# Must be set before any app module reads settings.
os.environ.update({
    "APP_ENV": "test",
    "FRONTEND_URLS": "http://localhost:5173",
    "DATABASE_URL": os.environ.get("TEST_DATABASE_URL", "postgresql://bams:bams@localhost:5432/bams_test"),
    "TOKEN_SECRET": "test-secret-value",
    "COOKIE_SECURE": "false",
    "COOKIE_SAMESITE": "lax",
    "RATE_LIMIT_ENABLED": "false",
    "EMAIL_MODE": "log",
    "STORE_NOTIFY_EMAIL": "owner@bamsthetics.test",
    "SUPABASE_URL": "https://supa.test",
    "SUPABASE_SERVICE_ROLE_KEY": "service-key",
    "PAYSTACK_SECRET_KEY": "sk_test_unit",
})

import json  # noqa: E402
import pathlib  # noqa: E402

import httpx  # noqa: E402
import psycopg  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import ratelimit  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import make_pool, truncate_all  # noqa: E402
from app.emails import OutboxMailer  # noqa: E402
from app.errors import ApiError  # noqa: E402
from app.main import create_app  # noqa: E402
from app.storage import Storage  # noqa: E402
from tests.helpers import admin_login, product_payload, setup_admin, upload_photo  # noqa: E402

MIGRATIONS = sorted((pathlib.Path(__file__).resolve().parent.parent / "migrations").glob("*.sql"))


class FakePaystack:
    """Stands in for Paystack. Tests add entries to `payments` keyed by reference."""

    def __init__(self):
        self.payments: dict[str, dict] = {}
        self.calls: list[str] = []
        self.refunds: list[tuple] = []
        self.refund_error: str | None = None
        self.on_verify = None  # optional callback, used to simulate races

    def refund(self, reference: str, amount_kobo=None) -> dict:
        if self.refund_error:
            from app.errors import ApiError as _E
            raise _E(502, self.refund_error)
        if reference not in self.payments:
            from app.errors import ApiError as _E
            raise _E(502, "Paystack did not accept the refund.")
        self.refunds.append((reference, amount_kobo))
        return {"id": 555 + len(self.refunds), "transaction": reference, "amount": amount_kobo}

    def verify(self, reference: str) -> dict:
        self.calls.append(reference)
        if self.on_verify:
            self.on_verify(reference)
        if reference not in self.payments:
            raise ApiError(400, "We could not find this payment. Please contact us if you were charged.")
        return self.payments[reference]


def paid(amount_naira: int, *, pid: int = 1, channel: str = "card") -> dict:
    return {"id": pid, "status": "success", "amount": amount_naira * 100, "currency": "NGN", "channel": channel}


class StorageFake:
    """In-memory Supabase Storage. `objects` maps (bucket, path) -> created_at (ISO string)."""

    def __init__(self):
        self.uploads: list = []      # paths uploaded, plus ("deleted", body) tuples, for older tests
        self.objects: dict = {}

    def transport(self):
        from datetime import datetime, timezone

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if request.method == "POST" and path.startswith("/storage/v1/object/list/"):
                bucket = path.rsplit("/", 1)[-1]
                body = json.loads(request.content or b"{}")
                prefix = body.get("prefix", "").rstrip("/") + "/"
                rows = [{"name": p[len(prefix):], "created_at": created}
                        for (b, p), created in self.objects.items()
                        if b == bucket and p.startswith(prefix) and "/" not in p[len(prefix):]]
                return httpx.Response(200, json=rows)
            if request.method == "POST" and path.startswith("/storage/v1/object/"):
                rest = path[len("/storage/v1/object/"):]
                bucket, _, obj = rest.partition("/")
                self.uploads.append(path)
                self.objects[(bucket, obj)] = datetime.now(timezone.utc).isoformat()
                return httpx.Response(200, json={"Key": path})
            if request.method == "DELETE":
                body = request.read().decode()
                self.uploads.append(("deleted", body))
                bucket = path.rsplit("/", 1)[-1]
                for name in json.loads(body).get("prefixes", []):
                    self.objects.pop((bucket, name), None)
                return httpx.Response(200, json={})
            return httpx.Response(404, json={"error": "not found"})

        return httpx.MockTransport(handler)


@pytest.fixture(scope="session")
def migrated():
    url = get_settings().database_url
    with psycopg.connect(url, autocommit=True) as conn:
        for path in MIGRATIONS:
            conn.execute(path.read_text(encoding="utf-8"))
    yield url


@pytest.fixture
def app(migrated):
    application = create_app()
    pool = make_pool(get_settings().database_url, 5)
    pool.open(wait=True)
    storage_fake = StorageFake()
    application.state.pool = pool
    application.state.mailer = OutboxMailer()
    application.state.storage = Storage("https://supa.test", "service-key", transport=storage_fake.transport())
    application.state.paystack = FakePaystack()
    application.state.storage_fake = storage_fake
    application.state.uploads = storage_fake.uploads
    with pool.connection() as conn:
        truncate_all(conn)
    ratelimit.reset()
    yield application
    pool.close()


@pytest.fixture
def client(app):
    """A visitor. TestClient without `with` does not run the lifespan, so our fakes stay in place."""
    return TestClient(app)


@pytest.fixture
def make_client(app):
    return lambda: TestClient(app)


@pytest.fixture
def shop(client, app, make_client):
    """An owner with a category and one product that has 5 units of 'Blush' in stock."""
    setup_admin(make_client())
    admin = make_client()
    admin_login(admin, app)
    admin.post("/admin/categories", json={"slug": "bags", "name": "Bags", "visible": True})
    url = upload_photo(admin).json()["url"]
    res = admin.post("/admin/products", json=product_payload(
        images=[url], variants=["Blush"], variantStock={"Blush": 5}, priceNaira=12000))
    assert res.status_code == 201, res.text
    return {"product_id": res.json()["product"]["id"], "admin": admin}

"""Cleanup jobs: expired sessions and tokens, email retries, paid-without-order flags, orphan images."""
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.emails import FailingMailer, OutboxMailer, deliver
from app.jobs import delete_orphan_images, flag_paid_without_order, retry_failed_emails, run_hourly
from tests.helpers import register_and_verify


def test_expired_sessions_are_removed(client, app):
    register_and_verify(client, app)
    with app.state.pool.connection() as conn:
        conn.execute("update sessions set expires_at = now() - interval '1 minute'")
        conn.execute("select 1")
    with app.state.pool.connection() as conn:
        result = run_hourly(conn, OutboxMailer())
        assert result["sessions"] >= 1
        assert conn.execute("select count(*) as n from sessions").fetchone()["n"] == 0


def test_old_used_reset_tokens_are_removed_recent_ones_kept(client, app):
    register_and_verify(client, app)
    client.post("/auth/forgot-password", json={"email": "ada@example.com"})
    with app.state.pool.connection() as conn:
        conn.execute("update password_reset_tokens set used_at = now() - interval '3 days', expires_at = now() - interval '2 days'")
        conn.execute("insert into password_reset_tokens (token_hash, customer_id, expires_at) "
                     "select 'recent', id, now() + interval '1 hour' from customers")
    with app.state.pool.connection() as conn:
        run_hourly(conn, OutboxMailer())
        left = [r["token_hash"] for r in conn.execute("select token_hash from password_reset_tokens").fetchall()]
    assert left == ["recent"]


def test_failed_emails_are_retried_until_sent(app):
    with app.state.pool.connection() as conn:
        deliver(conn, FailingMailer(), to="a@b.co", subject="Order update", text="Hello", html=None, kind="status_update")
        row = conn.execute("select * from email_log").fetchone()
        assert row["delivery_status"] == "Failed" and row["attempts"] == 1 and row["body_text"] == "Hello"

        mailer = OutboxMailer()
        result = retry_failed_emails(conn, mailer)
        assert result == {"sent": 1, "failed": 0}
        assert mailer.outbox[0]["subject"] == "Order update"
        assert conn.execute("select delivery_status from email_log").fetchone()["delivery_status"] == "Sent"


def test_emails_stop_retrying_after_three_attempts(app):
    with app.state.pool.connection() as conn:
        deliver(conn, FailingMailer(), to="a@b.co", subject="s", text="t", html=None, kind="x")
        for expected in (2, 3):
            retry_failed_emails(conn, FailingMailer())
            assert conn.execute("select attempts from email_log").fetchone()["attempts"] == expected
        result = retry_failed_emails(conn, FailingMailer())
        assert result == {"sent": 0, "failed": 0}  # no longer retried


def test_paid_transaction_without_order_is_flagged_once(app):
    with app.state.pool.connection() as conn:
        conn.execute(
            """insert into transactions (reference, customer_email, amount_naira, status, created_at)
               values ('PSK_orphan', 'ada@example.com', 13500, 'Successful', now() - interval '2 hours')""")
        assert flag_paid_without_order(conn) == 1
        assert flag_paid_without_order(conn) == 0
        row = conn.execute("select action, detail from activity_log where action = 'payment_needs_order'").fetchone()
        assert "PSK_orphan" in row["detail"]


def test_recent_paid_transaction_is_not_flagged_yet(app):
    with app.state.pool.connection() as conn:
        conn.execute("insert into transactions (reference, customer_email, amount_naira, status) "
                     "values ('PSK_fresh', 'a@b.co', 100, 'Successful')")
        assert flag_paid_without_order(conn) == 0


def test_orphan_images_are_deleted_only_when_old_and_unused(client, app, shop):
    """Old and unused -> deleted. Used by a product -> kept. Recent and unused -> kept."""
    settings = get_settings()
    fake = app.state.storage_fake
    old = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    fresh = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()

    used_url = app.state.storage.public_url("store-images", "products/used.png")
    with app.state.pool.connection() as conn:
        conn.execute("update products set images = %s", ([used_url],))
    fake.objects[("store-images", "products/used.png")] = old
    fake.objects[("store-images", "products/abandoned.png")] = old
    fake.objects[("store-images", "variants/fresh.png")] = fresh

    with app.state.pool.connection() as conn:
        result = delete_orphan_images(conn, app.state.storage, settings)
    assert result["store-images"] == 1
    assert ("store-images", "products/abandoned.png") not in fake.objects
    assert ("store-images", "products/used.png") in fake.objects
    assert ("store-images", "variants/fresh.png") in fake.objects


def test_hourly_job_reports_what_it_did(client, app):
    with app.state.pool.connection() as conn:
        result = run_hourly(conn, OutboxMailer())
    assert set(result) == {"sessions", "tokens", "emails", "paidWithoutOrder"}

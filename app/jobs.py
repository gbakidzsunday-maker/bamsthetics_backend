"""Background cleanup, run by a scheduler (Render Cron) through `python -m app.cli jobs`.

hourly: expire sessions and tokens, retry failed emails, flag paid transactions with no order
daily:  delete uploaded images that no record points to (older than 7 days)
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from psycopg import Connection

from app.config import Settings
from app.emails import MailError, Mailer
from app.storage import Storage

log = logging.getLogger("bams.jobs")
MAX_EMAIL_ATTEMPTS = 3
ORPHAN_GRACE_DAYS = 7


def expire_sessions(conn: Connection) -> int:
    return conn.execute("delete from sessions where expires_at < now()").rowcount


def expire_tokens(conn: Connection) -> dict:
    resets = conn.execute(
        "delete from password_reset_tokens where expires_at < now() - interval '1 day' "
        "or (used_at is not null and used_at < now() - interval '1 day')"
    ).rowcount
    challenges = conn.execute("delete from admin_2fa_challenges where expires_at < now() - interval '1 day'").rowcount
    verify = conn.execute(
        "update customers set email_verify_token_hash = null, email_verify_expires_at = null "
        "where email_verify_expires_at < now()"
    ).rowcount
    return {"resets": resets, "challenges": challenges, "verifyTokens": verify}


def retry_failed_emails(conn: Connection, mailer: Mailer) -> dict:
    rows = conn.execute(
        """select id, customer_email, subject, body_text, body_html, attempts from email_log
           where delivery_status = 'Failed' and attempts < %s and body_text is not null
           order by sent_at limit 100""",
        (MAX_EMAIL_ATTEMPTS,),
    ).fetchall()
    sent = failed = 0
    for r in rows:
        try:
            mailer.send(to=r["customer_email"], subject=r["subject"], text=r["body_text"], html=r["body_html"])
            conn.execute("update email_log set delivery_status = 'Sent', error = null where id = %s", (r["id"],))
            sent += 1
        except MailError as exc:
            conn.execute("update email_log set attempts = attempts + 1, error = %s where id = %s",
                         (str(exc)[:300], r["id"]))
            failed += 1
    return {"sent": sent, "failed": failed}


def flag_paid_without_order(conn: Connection) -> int:
    """A payment that reached Paystack but has no order after an hour needs a person to look at it."""
    rows = conn.execute(
        """select t.reference, t.amount_naira, t.customer_email from transactions t
           where t.status = 'Successful' and t.order_id is null
             and t.created_at < now() - interval '1 hour'
             and not exists (select 1 from activity_log a
                             where a.action = 'payment_needs_order' and a.detail like t.reference || '%')"""
    ).fetchall()
    for r in rows:
        conn.execute(
            "insert into activity_log (actor, action, detail) values ('system', 'payment_needs_order', %s)",
            (f"{r['reference']} NGN {r['amount_naira']:,} from {r['customer_email']} has no order. Check and refund or fulfil.",),
        )
    return len(rows)


def run_hourly(conn: Connection, mailer: Mailer) -> dict:
    return {
        "sessions": expire_sessions(conn),
        "tokens": expire_tokens(conn),
        "emails": retry_failed_emails(conn, mailer),
        "paidWithoutOrder": flag_paid_without_order(conn),
    }


def _referenced_urls(conn: Connection) -> set[str]:
    urls: set[str] = set()
    for sql in (
        "select unnest(images) as u from products",
        "select image_url as u from product_option_variants where image_url is not null",
        "select image_url as u from categories where image_url is not null",
        "select unnest(photos) as u from complaints",
        "select unnest(photos) as u from complaint_messages",
        "select unnest(photos) as u from reviews",
    ):
        urls.update(r["u"] for r in conn.execute(sql).fetchall() if r["u"])
    return urls


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def delete_orphan_images(conn: Connection, storage: Storage, settings: Settings, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=ORPHAN_GRACE_DAYS)
    referenced = _referenced_urls(conn)
    deleted = {}
    for bucket, folders in (
        (settings.supabase_bucket_store, ["products", "categories", "variants"]),
        (settings.supabase_bucket_complaints, ["complaints"]),
    ):
        orphans = []
        for folder in folders:
            for obj in storage.list_folder(bucket, folder):
                created = _parse_time(obj.get("created_at"))
                if created is None or created > cutoff:
                    continue  # too new, or unknown age: keep it
                if storage.public_url(bucket, obj["name"]) in referenced:
                    continue
                orphans.append(obj["name"])
        storage.delete(bucket, orphans)
        deleted[bucket] = len(orphans)
    return deleted


def run_daily(conn: Connection, storage: Storage, settings: Settings) -> dict:
    return {"orphanImages": delete_orphan_images(conn, storage, settings)}

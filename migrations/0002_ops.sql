-- 0002_ops.sql — support for review moderation, refunds, staff, settings and the cleanup jobs.

-- Keep the email body so a failed email can be retried later.
alter table email_log add column if not exists body_text text;
alter table email_log add column if not exists body_html text;
alter table email_log add column if not exists attempts int not null default 1;
create index if not exists email_log_retry_idx on email_log (delivery_status, attempts);

-- Refunds: remember the Paystack refund reference for each refund.
alter table transactions add column if not exists refund_reference text;

-- A review belongs to one delivered order for one product; one review per pair.
create unique index if not exists reviews_order_product_uidx on reviews (order_number, product_id)
  where order_number is not null;

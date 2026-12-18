-- 0004_admin_ops.sql — private order notes for the admin area.
create table if not exists order_private_notes (
  id          uuid primary key default gen_random_uuid(),
  order_id    uuid not null references orders(id) on delete cascade,
  author      text not null,
  text        text not null,
  created_at  timestamptz not null default now()
);
create index if not exists order_private_notes_order_idx on order_private_notes (order_id, created_at);

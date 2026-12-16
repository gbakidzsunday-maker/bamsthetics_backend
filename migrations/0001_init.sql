-- 0001_init.sql  — Bamsthetics.ng schema (Supabase Postgres)
create extension if not exists pgcrypto;

create table if not exists customers (
  id                       uuid primary key default gen_random_uuid(),
  full_name                text not null,
  email                    text not null unique,
  pending_email            text,
  phone                    text not null default '',
  password_hash            text not null,
  email_verified           boolean not null default false,
  email_verify_token_hash  text,
  email_verify_expires_at  timestamptz,
  notify_order_updates     boolean not null default true,
  notify_offers            boolean not null default false,
  home_street              text not null default '',
  home_landmark            text not null default '',
  home_city                text not null default '',
  home_state               text not null default '',
  created_at               timestamptz not null default now(),
  updated_at               timestamptz not null default now()
);

create table if not exists customer_addresses (
  id               uuid primary key default gen_random_uuid(),
  customer_id      uuid not null references customers(id) on delete cascade,
  label            text not null default '',
  recipient_name   text not null default '',
  recipient_phone  text not null default '',
  street           text not null,
  landmark         text not null default '',
  city             text not null,
  state            text not null,
  is_default       boolean not null default false
);

create table if not exists wishlist_items (
  customer_id  uuid not null references customers(id) on delete cascade,
  product_id   uuid not null,
  created_at   timestamptz not null default now(),
  primary key (customer_id, product_id)
);

create table if not exists sessions (
  id            uuid primary key default gen_random_uuid(),
  customer_id   uuid references customers(id) on delete cascade,
  admin_id      uuid,
  token_hash    text not null unique,
  expires_at    timestamptz not null,
  user_agent    text,
  created_at    timestamptz not null default now(),
  check ((customer_id is null) <> (admin_id is null))
);

create table if not exists password_reset_tokens (
  token_hash   text primary key,
  customer_id  uuid not null references customers(id) on delete cascade,
  expires_at   timestamptz not null,
  used_at      timestamptz
);

create table if not exists admins (
  id             uuid primary key default gen_random_uuid(),
  name           text not null,
  email          text not null unique,
  password_hash  text not null,
  role           text not null check (role in ('owner', 'staff')),
  active         boolean not null default true,
  last_login_at  timestamptz,
  created_at     timestamptz not null default now()
);

create table if not exists admin_2fa_challenges (
  id              uuid primary key default gen_random_uuid(),
  admin_id        uuid not null references admins(id) on delete cascade,
  challenge_hash  text not null unique,
  code_hash       text not null,
  attempts        int not null default 0,
  expires_at      timestamptz not null,
  used_at         timestamptz
);

create table if not exists categories (
  id              uuid primary key default gen_random_uuid(),
  slug            text not null unique,
  name            text not null,
  description     text not null default '',
  image_url       text,
  visible         boolean not null default true,
  show_when_empty boolean not null default false,
  sort_order      int not null default 0
);

create table if not exists products (
  id              uuid primary key default gen_random_uuid(),
  name            text not null,
  short_note      text not null default '',
  description     text not null default '',
  price_naira     int not null check (price_naira >= 0),
  images          text[] not null default '{}',
  status_note     text not null default 'In Stock',
  variant_label   text not null default 'Option',
  sold_out        boolean not null default false,
  in_stock        boolean not null default true,
  featured        boolean not null default false,
  visible         boolean not null default true,
  dimensions      text,
  rating_average  numeric(3,2) not null default 0,
  rating_count    int not null default 0,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now()
);

create table if not exists product_categories (
  product_id   uuid references products(id) on delete cascade,
  category_id  uuid references categories(id) on delete cascade,
  primary key (product_id, category_id)
);

create table if not exists product_simple_variants (
  product_id  uuid references products(id) on delete cascade,
  label       text not null,
  stock       int not null default 0 check (stock >= 0),
  primary key (product_id, label)
);

create table if not exists product_option_groups (
  product_id     uuid references products(id) on delete cascade,
  position       int not null,
  name           text not null,
  option_values  text[] not null,
  primary key (product_id, position)
);

create table if not exists product_option_variants (
  id           text primary key,
  product_id   uuid not null references products(id) on delete cascade,
  options      jsonb not null,
  price_naira  int check (price_naira is null or price_naira > 0),
  stock        int not null default 0 check (stock >= 0),
  image_url    text
);

create table if not exists delivery_zones (
  id               text primary key,
  name             text not null,
  area             text not null,
  fee_naira        int not null,
  eta              text not null,
  requires_address boolean not null default true
);

create table if not exists store_settings (
  id          int primary key default 1 check (id = 1),
  data        jsonb not null,
  updated_at  timestamptz not null default now()
);

create table if not exists discount_codes (
  code                 text primary key,
  type                 text not null check (type in ('percent', 'fixed', 'free_delivery')),
  value                int not null default 0,
  min_subtotal_naira   int not null default 0,
  starts_at            timestamptz,
  ends_at              timestamptz,
  max_uses             int,
  one_use_per_customer boolean not null default false,
  label                text not null,
  active               boolean not null default true,
  uses_count           int not null default 0,
  created_at           timestamptz not null default now()
);

create table if not exists discount_redemptions (
  id          uuid primary key default gen_random_uuid(),
  code        text not null references discount_codes(code),
  email       text not null,
  order_id    uuid,
  created_at  timestamptz not null default now()
);

create table if not exists newsletter_subscribers (
  id            uuid primary key default gen_random_uuid(),
  email         text not null unique,
  unsubscribed  boolean not null default false,
  created_at    timestamptz not null default now()
);

create table if not exists orders (
  id                   uuid primary key default gen_random_uuid(),
  order_number         text not null unique,
  reference            text not null unique,
  customer_id          uuid references customers(id) on delete set null,
  status               text not null,
  customer_name        text not null,
  email                text not null,
  phone                text not null,
  recipient_name       text,
  recipient_phone      text,
  delivery_type        text not null check (delivery_type in ('pickup', 'delivery')),
  delivery_zone_name   text not null,
  address              text not null default '',
  note                 text not null default '',
  subtotal_naira       int not null,
  discount_code        text,
  discount_naira       int not null default 0,
  delivery_fee_naira   int not null default 0,
  paystack_fee_naira   int not null default 0,
  total_naira          int not null,
  refunded_naira       int not null default 0,
  channel              text not null,
  paystack_verified    boolean not null default false,
  shipping_courier     text,
  tracking_note        text,
  shipped_at           timestamptz,
  delivered_at         timestamptz,
  guest_token_hash     text,
  cancel_requested     boolean not null default false,
  created_at           timestamptz not null default now(),
  updated_at           timestamptz not null default now()
);

create table if not exists order_items (
  id                 uuid primary key default gen_random_uuid(),
  order_id           uuid not null references orders(id) on delete cascade,
  product_id         uuid references products(id) on delete set null,
  product_name       text not null,
  variant_label      text not null default '',
  quantity           int not null check (quantity > 0),
  unit_price_naira   int not null,
  line_total_naira   int not null,
  image_url          text
);

create table if not exists order_status_history (
  id              uuid primary key default gen_random_uuid(),
  order_id        uuid not null references orders(id) on delete cascade,
  from_status     text,
  to_status       text not null,
  changed_by      text not null,
  reason          text,
  public_message  text,
  created_at      timestamptz not null default now()
);

create table if not exists email_log (
  id               uuid primary key default gen_random_uuid(),
  order_id         uuid references orders(id) on delete cascade,
  customer_email   text not null,
  subject          text not null,
  kind             text not null default '',
  delivery_status  text not null check (delivery_status in ('Sent', 'Failed')),
  error            text,
  sent_at          timestamptz not null default now()
);

create table if not exists transactions (
  id              uuid primary key default gen_random_uuid(),
  reference       text not null unique,
  order_id        uuid references orders(id) on delete set null,
  customer_email  text not null,
  amount_naira    int not null,
  status          text not null check (status in ('Successful', 'Failed', 'Abandoned', 'Refunded')),
  channel         text,
  paystack_id     text,
  refunded_naira  int not null default 0,
  created_at      timestamptz not null default now()
);

create table if not exists reviews (
  id            uuid primary key default gen_random_uuid(),
  product_id    uuid not null references products(id) on delete cascade,
  customer_id   uuid references customers(id) on delete set null,
  order_number  text,
  author_name   text not null,
  rating        int not null check (rating between 1 and 5),
  text          text not null,
  photos        text[] not null default '{}',
  status        text not null default 'Pending' check (status in ('Pending', 'Approved', 'Hidden')),
  reply         text,
  created_at    timestamptz not null default now()
);

create table if not exists complaints (
  id            uuid primary key default gen_random_uuid(),
  reference     text not null unique,
  customer_id   uuid references customers(id) on delete set null,
  problem_type  text not null,
  order_number  text,
  email         text not null,
  phone         text not null,
  description   text not null,
  photos        text[] not null default '{}',
  status        text not null default 'Received'
                check (status in ('Received','In review','Awaiting your reply','Resolved','Closed')),
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

create table if not exists complaint_messages (
  id            uuid primary key default gen_random_uuid(),
  complaint_id  uuid not null references complaints(id) on delete cascade,
  author_type   text not null check (author_type in ('customer', 'admin')),
  text          text not null,
  photos        text[] not null default '{}',
  created_at    timestamptz not null default now()
);

create table if not exists activity_log (
  id          uuid primary key default gen_random_uuid(),
  actor       text not null,
  action      text not null,
  detail      text,
  created_at  timestamptz not null default now()
);

create index if not exists products_visible_idx on products (visible, in_stock);
create index if not exists orders_customer_idx on orders (customer_id, created_at desc);
create index if not exists orders_status_idx on orders (status);
create index if not exists transactions_status_idx on transactions (status, created_at);
create index if not exists sessions_expires_idx on sessions (expires_at);
create index if not exists reviews_product_idx on reviews (product_id, status);

-- ---------- seed data (matches the frontend defaults) ----------
insert into delivery_zones (id, name, area, fee_naira, eta, requires_address) values
  ('abeokuta-pickup',     'Abeokuta Studio Pickup', 'Ibara / Oke-Ilewo, Abeokuta', 0,    'Ready same day (Mon–Sat)', false),
  ('abeokuta-doorstep',   'Within Abeokuta',        'All Abeokuta neighbourhoods', 1500, 'Same day or next morning', true),
  ('ogun-express',        'Ogun State Express',     'Sagamu, Ijebu-Ode, Ota & Ifo', 2500, '1–2 working days', true),
  ('lagos-ibadan',        'Lagos & Ibadan',         'Lagos and Oyo State',          3500, '2–3 working days', true),
  ('nationwide-waybill',  'Nationwide Waybill',     'Rest of Nigeria',              4500, '3–5 working days', true)
on conflict (id) do nothing;

insert into store_settings (id, data) values (1, '{
  "customerPaysFee": true,
  "paystackFeePercent": 0.015,
  "paystackFeeFlat": 100,
  "paystackFeeFlatWaivedBelow": 2500,
  "paystackFeeCap": 2000,
  "lowStockThreshold": 3,
  "returnWindowDays": 3,
  "refundApprovalDays": 2,
  "faultReportHours": 48,
  "paystackFeeInfoNote": "This fee is charged by Paystack, our payment provider, to process your payment."
}'::jsonb)
on conflict (id) do nothing;

insert into discount_codes (code, type, value, min_subtotal_naira, one_use_per_customer, label)
values ('WELCOME10', 'percent', 10, 0, true, '10% off your first order')
on conflict (code) do nothing;

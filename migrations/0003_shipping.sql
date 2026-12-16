-- 0003_shipping.sql — admin-defined shipping locations with weight-based fees.

-- Products carry a weight; the order's shipping weight is the sum over its lines.
alter table products add column if not exists weight_grams int not null default 500
  check (weight_grams between 1 and 50000);
alter table orders add column if not exists shipping_weight_grams int not null default 0;

create table if not exists shipping_locations (
  id           uuid primary key default gen_random_uuid(),
  name         text not null,
  area         text not null default '',
  eta          text not null default '',
  states       text[] not null default '{}',   -- lower-case state names, e.g. {ogun}
  cities       text[] not null default '{}',   -- lower-case city names, e.g. {abeokuta}
  is_catch_all boolean not null default false, -- used when nothing else matches
  priority     int not null default 100,       -- lower wins among equal matches
  active       boolean not null default true,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now()
);

-- Bands are read in position order. A band covers weights up to max_weight_grams.
-- The last band of every location has max_weight_grams = null (no upper limit).
create table if not exists shipping_rate_bands (
  id                uuid primary key default gen_random_uuid(),
  location_id       uuid not null references shipping_locations(id) on delete cascade,
  position          int not null,
  max_weight_grams  int check (max_weight_grams is null or max_weight_grams > 0),
  fee_naira         int not null check (fee_naira >= 0),
  unique (location_id, position)
);

-- Seed: the same four locations and fees the frontend used, as one band each.
insert into shipping_locations (id, name, area, eta, states, cities, is_catch_all, priority) values
  ('a0000000-0000-0000-0000-000000000001', 'Within Abeokuta', 'All Abeokuta neighbourhoods',
   'Same day or next morning', '{}', '{abeokuta}', false, 10),
  ('a0000000-0000-0000-0000-000000000002', 'Ogun State Express', 'Sagamu, Ijebu-Ode, Ota & Ifo',
   '1–2 working days', '{ogun}', '{}', false, 50),
  ('a0000000-0000-0000-0000-000000000003', 'Lagos & Ibadan', 'Lagos and Oyo State',
   '2–3 working days', '{lagos,oyo}', '{}', false, 50),
  ('a0000000-0000-0000-0000-000000000004', 'Nationwide Waybill', 'Rest of Nigeria',
   '3–5 working days', '{}', '{}', true, 900)
on conflict (id) do nothing;

insert into shipping_rate_bands (location_id, position, max_weight_grams, fee_naira) values
  ('a0000000-0000-0000-0000-000000000001', 0, null, 1500),
  ('a0000000-0000-0000-0000-000000000002', 0, null, 2500),
  ('a0000000-0000-0000-0000-000000000003', 0, null, 3500),
  ('a0000000-0000-0000-0000-000000000004', 0, null, 4500)
on conflict (location_id, position) do nothing;

-- Pickup stays in delivery_zones. The other four zones are now shipping_locations.
delete from delivery_zones where id <> 'abeokuta-pickup';

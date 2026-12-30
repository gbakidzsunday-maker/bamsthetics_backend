# Bamsthetics.ng — Backend

FastAPI + Supabase Postgres + Supabase Storage + Flutterwave. Email goes through a Google Apps Script web app.

## What is included

| Area | Endpoints |
|---|---|
| Store | `/health`, `/store-config`, `/categories`, `/products`, `/products/new`, `/products/bestsellers`, `/products/random`, `/products/{id}`, `/newsletter` |
| Customer auth | `/auth/register`, `/auth/login`, `/auth/logout`, `/auth/logout-all`, `/auth/confirm-email`, `/auth/forgot-password`, `/auth/reset-password` |
| Account | `/me` (GET/PUT/DELETE), `/me/confirm-email`, `/me/change-password`, `/me/settings`, `/me/addresses…`, `/me/wishlist…`, `/me/orders…`, `/me/transactions`, `/me/complaints…` |
| Checkout | `/checkout/promo`, `/checkout/validate`, `/checkout/verify`, `/transactions/abandoned`, `/transactions/failed`, `/orders/track/{number}`, `/webhooks/flutterwave` |
| Complaints | `/complaints`, `/uploads` |
| Admin sign-in | `/admin/setup`, `/admin/login` (password + emailed code), `/admin/login/verify-2fa`, `/admin/auth-status`, `/admin/logout` |
| Reviews | `/products/{id}/reviews` (GET approved, POST after delivery), `/admin/reviews`, `/admin/reviews/{id}` (approve, hide, reply) |
| Admin | `/admin/uploads/images`, `/admin/products` (CRUD), `/admin/categories` (CRUD), `/admin/orders`, `/admin/orders/{n}/status`, `/admin/newsletter`, `/admin/discounts`, `/admin/activity` |
| Owner only | `/admin/staff` (list, create, change role, disable, reset password), `/admin/settings` (fees, return windows, etc.), `/admin/transactions`, `/admin/transactions/{id}/refund` |
| Shipping | `/shipping-locations` (public list), `/admin/shipping-locations` (any admin: create, edit, disable, delete) |

Staff accounts are either `owner` (everything) or `staff` (products, categories, orders, reviews, discounts and newsletter). Owners cannot demote or disable themselves, and disabling or demoting a person signs them out everywhere.

## Shipping

Shipping is set by admins, not hard-coded.

- **Locations** match an address in this order: a city listed on the location, then a state listed on it, then the catch-all location. Ties go to the lower priority number. If nothing matches and there is no catch-all, checkout says the address is not served.
- **Weight bands** set the fee. Each band covers orders up to a weight limit (inclusive). The last band of every location has no limit, so every weight has a fee. Limits must increase, and only the last band can be open-ended.
- **Order weight** is the sum of each product's weight (`weightGrams`, set per product, default 500 g) multiplied by its quantity.
- **Pickup** is free whatever the weight.

Each location has an `active` switch. Deleting a location sends its addresses to the catch-all; past orders keep the name and fee they were charged.

Seeded locations reproduce the original flat fees (Within Abeokuta, Ogun State Express, Lagos & Ibadan, Nationwide), each with one open-ended band, so nothing changes until an admin edits them.

## Refunds

`POST /admin/transactions/{id}/refund` calls Flutterwave's refund API first. The local records (payment, order, history) change only after Flutterwave accepts the refund. Payments taken through Paystack before the switch (`provider = 'paystack'`) cannot be refunded here; refund them in the Paystack dashboard. Refunds can be partial (`amountNaira`) or full. The customer is emailed.

## Reviews

A review is accepted only from the customer's email, for an order with status `Delivered` that contains the product. One review per product per order. New reviews are `Pending`; the product's average rating counts only `Approved` reviews.

## Scheduled jobs

Run these with a scheduler. On Render, create two **Cron Jobs** using the same repo and environment:

| Schedule | Command | What it does |
|---|---|---|
| Every hour (`0 * * * *`) | `python -m app.cli jobs hourly` | Deletes expired sessions and old tokens, retries failed emails (up to 3 attempts), flags payments with no order after an hour |
| Every day at 03:00 (`0 3 * * *`) | `python -m app.cli jobs daily` | Deletes uploaded images older than 7 days that no product, category, review or complaint uses |

Both print a JSON summary. Run `python -m app.cli jobs hourly` locally first to check the connection.

## 1. Set up Supabase

1. Create a project. In *Project Settings → Database → Connection string*, copy the **Session pooler** URI (port 5432) into `DATABASE_URL`. The direct connection is IPv6-only, so Render cannot reach it.
2. Storage → create two buckets: `store-images` (public) and `complaint-photos` (public).
3. Project Settings → API → copy the URL and the **service_role** key into `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`. Keep the service key secret.
4. Apply the schema (run again after every update; it is safe to repeat):
   ```bash
   python -m app.cli migrate
   ```

## 2. Set up Google Apps Script email

1. Open `apps_script/Code.gs` and follow the steps at the top of the file.
2. Put the `/exec` URL in `APPS_SCRIPT_URL` and the shared secret in `APPS_SCRIPT_SECRET`.
3. Run `testSend` once from the Apps Script editor to approve permissions.

Daily limits: about 100 emails a day on a personal Google account, about 1,500 on Workspace. OTP and reset emails count toward this. If you expect more, move to a paid email provider later; only `app/emails.py` changes.

## 3. Run locally

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                    # fill in test values
python -m app.cli migrate
uvicorn app.main:app --reload --port 8000
```

Open `http://localhost:8000/docs` (available only when `APP_ENV` is not `production`).

With `EMAIL_MODE=log` the emails are printed to the console instead of being sent, and the admin code is returned as `previewCode` in development only.

## 4. Run the tests

The tests use a real Postgres database. Use a separate database, never production.

```bash
createdb bams_test        # or create it in your local Postgres
export TEST_DATABASE_URL=postgresql://bams:bams@localhost:5432/bams_test
pytest
```

What the tests cover:

- **Money**: the processing fee matches the frontend's `calculatePaystackFee` on 16 sample amounts; zone and phone rules.
- **Checkout**: totals are recalculated on the server, promo codes (including one-use), stock checks, idempotent verification, amount mismatch, failed payments, a stock sell-out during payment (the payment is kept and the order is refused), webhooks with signature checks, guest tracking.
- **Auth**: register, verify email, login, logout, password reset (single use, expiry), email-change confirmation, generic messages that do not reveal accounts.
- **Admin**: one-time owner setup, password plus emailed code, lock after 5 wrong codes, image uploads checked by content, product and category CRUD, option-variant stability, storage cleanup on delete.
- **Email**: the Apps Script sender (success, refusal, HTTP error, redirect, unreachable).
- **Rate limits** on login.
- **Reviews**: delivered-order rule, one per order, approval updates the average.
- **Shipping**: location matching order, weight bands and their limits, weight summed over lines, pickup is free, validation of bands, deleting a location, unserved addresses.
- **Owner**: staff permissions, self-demotion guard, sign-out on disable, settings validation, zone fee changes reaching checkout, full and partial refunds, Flutterwave refusal leaves records unchanged; a payment for another order's reference is rejected; Paystack-era payments are not refunded here.
- **Jobs**: expired sessions and tokens, email retry limit, paid-without-order flag, orphan image cleanup that keeps used and recent files.

## Project layout

```
Dockerfile, .dockerignore, docker-compose.yml, docker/initdb/   container build and local stack
```


```
app/
  main.py          app factory, CORS, routers
  config.py        settings from environment
  db.py            connection pool, migrations, test helper
  deps.py          database, external clients, signed-in customer/admin
  security.py      Argon2 passwords, HMAC token hashing, cookies
  emails.py        Apps Script sender, outbox for tests, email templates
  storage.py       Supabase Storage REST client
  flutterwave.py   transaction verify, refund and webhook signature
  fees.py          processing fee rule (matches the frontend)
  images.py        image type/size checks, metadata stripped
  ratelimit.py     per-IP sliding window
  schemas.py       request bodies (camelCase on the wire)
  routers/         public, auth, me, checkout, complaints, admin_auth, admin
  services/        pricing, checkout (order creation), catalog serializers, accounts
  jobs.py          hourly and daily cleanup
migrations/0001_init.sql
migrations/0002_ops.sql
migrations/0003_shipping.sql
migrations/0004_admin_ops.sql
migrations/0005_flutterwave.sql
apps_script/Code.gs
tests/             180 tests, real Postgres, fakes for Flutterwave/Storage/email
```

## Docker

The image runs the API as an unprivileged user with a health check on `/health`. Build it once and run it anywhere Docker runs.

```bash
docker build -t bamsthetics-api .                       # runtime image
docker build --target test -t bamsthetics-api:test .    # test image
```

Run the API against a database (from `.env`, or pass `-e` variables):

```bash
docker run --rm --env-file .env -p 8000:8000 bamsthetics-api
```

Local stack with Postgres in Docker:

```bash
docker compose up -d db                                  # Postgres 16; creates bams_dev and bams_test
docker compose run --rm api python -m app.cli migrate    # first time, and after each new migration
docker compose up api                                    # http://localhost:8000/docs
docker compose run --rm tests                            # full test suite against bams_test
```

Notes:

- The image listens on `$PORT` (default 8000) and starts uvicorn with `--proxy-headers`. Behind a proxy, the client address comes from `X-Forwarded-For`, so the login rate limit counts each visitor separately. Do not expose the container directly to the internet without a proxy in front of it, because anyone could then set that header.
- Migrations are not run on startup. Run `python -m app.cli migrate` as a separate step, so a bad migration cannot stop the API mid-deploy.
- `.env` is excluded from the image. Pass settings at runtime.

### Render

1. New **Web Service** → runtime **Docker** → point it at this repo (the `Dockerfile` at the root).
2. Environment: every variable from `.env.example`, with live keys and `APP_ENV=production`.
3. Pre-deploy command: `python -m app.cli migrate`.
4. Health check path: `/health`.
5. Cron jobs (section "Scheduled jobs") use the same image, with the command `python -m app.cli jobs hourly` or `jobs daily`.

## Deployment (Render, without Docker)

- Build: `pip install -r requirements.txt`
- Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Python 3.12. Set every variable from `.env.example`, with live Flutterwave keys (`FLUTTERWAVE_SECRET_KEY`, `FLUTTERWAVE_SECRET_HASH`) and `APP_ENV=production`.
- `FRONTEND_URLS` = your Vercel domains. `COOKIE_SECURE=true`, `COOKIE_SAMESITE=none`.
- Flutterwave dashboard → Settings → Webhooks: URL `https://<api>/webhooks/flutterwave`, and the secret hash set as `FLUTTERWAVE_SECRET_HASH`.
- Vercel frontend: set `VITE_API_BASE_URL` to the Render URL and redeploy.

## Known differences from BACKEND_DOCUMENTATION.md

Decisions taken while building (the spec should be updated to match):

1. **Email** uses Google Apps Script, not Resend.
2. **Password reset** sends a link (`#/reset-password?token=…`). The request field is `newPassword`, matching the frontend.
3. **Webhook and paid-without-order** payments are recorded, not turned into orders, because the server has no cart for them. The webhook records the payment but does not create the order, because the browser's cart is not available to the server. The order is created when the customer returns and `/checkout/verify` runs. Admins see "payment without order" in the activity log if a customer paid and never returned.
4. **"Confirm email change now"** button resends the link instead of applying the change. Applying it without the link would let anyone switch an account to an address they do not own.
5. **Forgot-password** never reveals whether an email has an account, including when the email fails to send.
6. The `product_option_groups` column is named `option_values`, because `values` is a reserved word in Postgres.

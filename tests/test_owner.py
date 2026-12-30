"""Owner-only admin: staff accounts and their permissions, settings, delivery zones, refunds."""
from tests.conftest import paid
from tests.helpers import admin_login, expected_total, item, verify_body


def _make_staff(owner_client, email="staff@bamsthetics.test", role="staff", password="staff-password-123"):
    res = owner_client.post("/admin/staff", json={"name": "Staff Member", "email": email,
                                                  "password": password, "role": role})
    assert res.status_code == 201, res.text
    return res.json()["staff"]


def _staff_session(make_client, app, email="staff@bamsthetics.test", password="staff-password-123"):
    client = make_client()
    admin_login(client, app, email=email, password=password)
    return client


# ---------- staff ----------

def test_owner_creates_staff_who_can_sign_in(shop, app, make_client):
    staff = _make_staff(shop["admin"])
    assert staff["role"] == "staff" and staff["active"] is True
    staff_client = _staff_session(make_client, app)
    assert staff_client.get("/admin/auth-status").json()["actor"]["role"] == "staff"


def test_staff_can_manage_products_but_not_owner_areas(shop, app, make_client):
    _make_staff(shop["admin"])
    staff = _staff_session(make_client, app)
    assert staff.get("/admin/products").status_code == 200
    assert staff.get("/admin/settings").status_code == 403
    assert staff.get("/admin/staff").status_code == 403
    assert staff.get("/admin/transactions").status_code == 403


def test_duplicate_staff_email_is_refused(shop):
    _make_staff(shop["admin"])
    res = shop["admin"].post("/admin/staff", json={"name": "Again", "email": "staff@bamsthetics.test",
                                                   "password": "another-password-1"})
    assert res.status_code == 409


def test_owner_cannot_demote_or_disable_self(shop, app):
    me = shop["admin"].get("/admin/auth-status").json()["actor"]
    demote = shop["admin"].put(f"/admin/staff/{me['id']}", json={"role": "staff"})
    disable = shop["admin"].put(f"/admin/staff/{me['id']}", json={"active": False})
    assert demote.status_code == 400 and disable.status_code == 400


def test_disabling_staff_signs_them_out_everywhere(shop, app, make_client):
    staff_record = _make_staff(shop["admin"])
    staff = _staff_session(make_client, app)
    assert staff.get("/admin/products").status_code == 200
    res = shop["admin"].put(f"/admin/staff/{staff_record['id']}", json={"active": False})
    assert res.status_code == 200 and res.json()["staff"]["active"] is False
    assert staff.get("/admin/products").status_code == 401
    assert _can_sign_in(make_client, "staff@bamsthetics.test", "staff-password-123") is False


def _can_sign_in(make_client, email, password):
    res = make_client().post("/admin/login", json={"email": email, "password": password})
    return res.status_code == 200


def test_owner_can_reset_staff_password(shop, app, make_client):
    staff_record = _make_staff(shop["admin"])
    res = shop["admin"].put(f"/admin/staff/{staff_record['id']}", json={"password": "fresh-staff-password"})
    assert res.status_code == 200
    assert _can_sign_in(make_client, "staff@bamsthetics.test", "fresh-staff-password")
    assert not _can_sign_in(make_client, "staff@bamsthetics.test", "staff-password-123")


# ---------- settings ----------

def test_settings_update_changes_the_public_store_config(shop, make_client):
    res = shop["admin"].put("/admin/settings", json={"paystackFeeCap": 3000, "returnWindowDays": 7})
    assert res.status_code == 200, res.text
    public = make_client().get("/store-config").json()["settings"]
    assert public["paystackFeeCap"] == 3000 and public["returnWindowDays"] == 7
    assert public["paystackFeePercent"] == 0.015  # untouched keys are kept


def test_settings_reject_out_of_range_values(shop):
    assert shop["admin"].put("/admin/settings", json={"paystackFeePercent": 0.9}).status_code == 422
    assert shop["admin"].put("/admin/settings", json={"lowStockThreshold": -1}).status_code == 422


def test_settings_change_affects_checkout_fee(shop, client):
    before = client.post("/checkout/validate", json={"items": [item(shop["product_id"])], "deliveryType": "pickup"}).json()
    shop["admin"].put("/admin/settings", json={"customerPaysFee": False})
    after = client.post("/checkout/validate", json={"items": [item(shop["product_id"])], "deliveryType": "pickup"}).json()
    assert before["paystackFeeNaira"] > 0 and after["paystackFeeNaira"] == 0 and after["totalNaira"] == 12000


# ---------- refunds ----------

def _paid_order(client, app, shop, ref):
    total = expected_total(12000, 1500)
    app.state.flutterwave.payments[ref] = paid(total)
    order = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"])).json()
    return order["order"], order["transaction"], total


def test_full_refund_marks_order_and_payment_refunded(client, app, shop):
    order, txn, total = _paid_order(client, app, shop, "PSK_refund_full")
    res = shop["admin"].post(f"/admin/transactions/{txn['id']}/refund", json={"reason": "Damaged"})
    assert res.status_code == 200, res.text
    assert res.json()["transaction"]["status"] == "Refunded"
    assert app.state.flutterwave.refunds == [("PSK_refund_full", total)]
    orders = shop["admin"].get("/admin/orders").json()["orders"]
    assert orders[0]["status"] == "Refunded" and orders[0]["refundedNaira"] == total
    assert any(m["to"] == "ada@example.com" and "refund" in m["subject"].lower() for m in app.state.mailer.outbox)


def test_partial_refund_then_no_more_than_remaining(client, app, shop):
    order, txn, total = _paid_order(client, app, shop, "PSK_refund_part")
    first = shop["admin"].post(f"/admin/transactions/{txn['id']}/refund", json={"amountNaira": 1000})
    assert first.status_code == 200 and first.json()["transaction"]["status"] == "Successful"
    assert first.json()["transaction"]["refundedNaira"] == 1000
    too_much = shop["admin"].post(f"/admin/transactions/{txn['id']}/refund", json={"amountNaira": total})
    assert too_much.status_code == 400
    rest = shop["admin"].post(f"/admin/transactions/{txn['id']}/refund", json={})
    assert rest.status_code == 200 and rest.json()["transaction"]["status"] == "Refunded"
    again = shop["admin"].post(f"/admin/transactions/{txn['id']}/refund", json={})
    assert again.status_code == 409


def test_refund_failure_at_paystack_changes_nothing(client, app, shop):
    order, txn, _ = _paid_order(client, app, shop, "PSK_refund_fail")
    app.state.flutterwave.refund_error = "Insufficient balance"
    res = shop["admin"].post(f"/admin/transactions/{txn['id']}/refund", json={})
    assert res.status_code == 502
    listed = shop["admin"].get("/admin/transactions").json()["transactions"][0]
    assert listed["status"] == "Successful" and listed["refundedNaira"] == 0


def test_staff_cannot_refund(shop, app, make_client):
    _make_staff(shop["admin"])
    _, txn, _ = _paid_order(shop["admin"], app, shop, "PSK_refund_staff")
    staff = _staff_session(make_client, app)
    assert staff.post(f"/admin/transactions/{txn['id']}/refund", json={}).status_code == 403


def test_failed_payment_cannot_be_refunded(shop, app):
    app.state.flutterwave.payments["PSK_nope"] = paid(100)
    from app.services.checkout import record_transaction
    with app.state.pool.connection() as conn:
        row = record_transaction(conn, reference="PSK_failed_txn", email="a@b.co", amount_naira=100,
                                 status="Failed", channel="card", provider_id="1")
    res = shop["admin"].post(f"/admin/transactions/{row['id']}/refund", json={})
    assert res.status_code == 409


def test_paystack_payment_is_not_refunded_through_flutterwave(shop, app):
    with app.state.pool.connection() as conn:
        conn.execute("""insert into transactions (reference, customer_email, amount_naira, status, channel, provider_id, provider)
                        values ('PSK_legacy', 'a@b.co', 5000, 'Successful', 'Card', '999', 'paystack')""")
        row = conn.execute("select id from transactions where reference = 'PSK_legacy'").fetchone()
    res = shop["admin"].post(f"/admin/transactions/{row['id']}/refund", json={})
    assert res.status_code == 409 and "Paystack dashboard" in res.json()["error"]
    assert app.state.flutterwave.refunds == []

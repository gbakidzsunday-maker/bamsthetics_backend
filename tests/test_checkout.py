"""Checkout end to end: totals, promo codes, Flutterwave verification, stock, idempotency, webhooks, tracking."""
import json


from app.config import get_settings
from tests.conftest import paid
from tests.helpers import ADDRESS, expected_total, item, verify_body



def test_validate_quotes_server_side_totals(client, shop):
    res = client.post("/checkout/validate", json={
        "items": [item(shop["product_id"])], "deliveryType": "delivery", "addressFields": ADDRESS,
    })
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["subtotalNaira"] == 12000
    assert data["deliveryFeeNaira"] == 1500  # Within Abeokuta
    assert data["totalNaira"] == expected_total(12000, 1500)


def test_pickup_has_no_delivery_fee(client, shop):
    data = client.post("/checkout/validate", json={
        "items": [item(shop["product_id"])], "deliveryType": "pickup",
    }).json()
    assert data["deliveryFeeNaira"] == 0 and data["totalNaira"] == expected_total(12000, 0)


def test_welcome_code_discounts_ten_percent(client, shop):
    data = client.post("/checkout/validate", json={
        "items": [item(shop["product_id"])], "deliveryType": "delivery", "addressFields": ADDRESS,
        "discountCode": "welcome10",
    }).json()
    assert data["discountNaira"] == 1200
    assert data["totalNaira"] == expected_total(12000, 1500, discount=1200)


def test_unknown_promo_code_is_refused(client, shop):
    res = client.post("/checkout/validate", json={
        "items": [item(shop["product_id"])], "deliveryType": "pickup", "discountCode": "NOPE",
    })
    assert res.status_code == 400 and "not valid" in res.json()["error"]


def test_out_of_stock_and_bad_quantity_are_refused(client, shop):
    too_many = client.post("/checkout/validate", json={"items": [item(shop["product_id"], qty=6)], "deliveryType": "pickup"})
    assert too_many.status_code == 409 and "Only 5 left" in too_many.json()["error"]
    zero = client.post("/checkout/validate", json={"items": [item(shop["product_id"], qty=0)], "deliveryType": "pickup"})
    assert zero.status_code == 422


def test_guest_checkout_creates_order_once_and_decrements_stock(client, app, shop):
    ref = "PSK_guest_1"
    total = expected_total(12000, 1500)
    app.state.flutterwave.payments[ref] = paid(total)

    res = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"]))
    assert res.status_code == 200, res.text
    order = res.json()["order"]
    assert order["orderNumber"].startswith("BAM") and order["status"] == "Paid"
    assert order["totalNaira"] == total
    assert res.json()["trackingToken"]
    assert app.state.flutterwave.calls == [ref]

    # Same reference again: same order, Paystack not asked again, stock not taken twice.
    again = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"]))
    assert again.json()["order"]["orderNumber"] == order["orderNumber"]
    assert app.state.flutterwave.calls == [ref]

    stock = shop["admin"].get("/admin/products").json()["products"][0]["variantStock"]["Blush"]
    assert stock == 4

    sent = [m for m in app.state.mailer.outbox if m["to"] == "ada@example.com" and "received" in m["subject"]]
    assert len(sent) == 1
    assert any(m["to"] == "owner@bamsthetics.test" and "New order" in m["subject"] for m in app.state.mailer.outbox)


def test_amount_mismatch_is_refused_and_recorded(client, app, shop):
    ref = "PSK_wrong_amount"
    app.state.flutterwave.payments[ref] = paid(100)  # customer paid far less than the total
    res = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"]))
    assert res.status_code == 400
    assert "total changed" in res.json()["error"]
    with app.state.pool.connection() as conn:
        status = conn.execute("select status from transactions where reference = %s", (ref,)).fetchone()["status"]
        assert status == "Failed"
        assert conn.execute("select count(*) as n from orders").fetchone()["n"] == 0


def test_failed_payment_is_recorded_not_ordered(client, app, shop):
    ref = "PSK_failed"
    app.state.flutterwave.payments[ref] = {"id": 9, "status": "failed", "amount": 0, "currency": "NGN"}
    res = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"], transaction_id="9"))
    assert res.status_code == 400
    with app.state.pool.connection() as conn:
        assert conn.execute("select status from transactions where reference = %s", (ref,)).fetchone()["status"] == "Failed"


def test_unknown_reference_is_refused(client, shop):
    res = client.post("/checkout/verify", json=verify_body("PSK_missing", shop["product_id"]))
    assert res.status_code == 400


def test_stock_sold_out_during_payment_keeps_payment_and_refuses_order(client, app, shop, monkeypatch):
    """Simulates a race: the last unit is sold between the quote and the stock update."""
    import app.routers.checkout as checkout_module

    real_build = checkout_module.build_quote

    def build_then_sell_out(*args, **kwargs):
        quote = real_build(*args, **kwargs)
        with app.state.pool.connection() as conn:
            conn.execute("update product_simple_variants set stock = 0")
        return quote

    monkeypatch.setattr(checkout_module, "build_quote", build_then_sell_out)
    ref = "PSK_race"
    app.state.flutterwave.payments[ref] = paid(expected_total(12000, 1500))
    res = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"]))
    assert res.status_code == 409
    assert "refund or replacement" in res.json()["error"]
    with app.state.pool.connection() as conn:
        txn = conn.execute("select status, order_id from transactions where reference = %s", (ref,)).fetchone()
        assert txn["status"] == "Successful" and txn["order_id"] is None
        assert conn.execute("select count(*) as n from orders").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from activity_log where action = 'payment_stock_conflict'").fetchone()["n"] == 1


def test_one_use_promo_cannot_be_reused_by_same_email(client, app, shop):
    ref = "PSK_promo_1"
    total = expected_total(12000, 1500, discount=1200)
    app.state.flutterwave.payments[ref] = paid(total)
    ok = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"], discountCode="WELCOME10"))
    assert ok.status_code == 200, ok.text
    again = client.post("/checkout/validate", json={
        "items": [item(shop["product_id"])], "deliveryType": "delivery", "addressFields": ADDRESS,
        "discountCode": "WELCOME10", "email": "ada@example.com",
    })
    assert again.status_code == 400 and "already used" in again.json()["error"]


def test_webhook_rejects_bad_signature_and_records_good_one(client, app):
    secret = get_settings().flutterwave_secret_hash
    event = {"event": "charge.completed", "data": {"id": 77, "tx_ref": "PSK_hook", "status": "successful",
                                                   "amount": 13500, "currency": "NGN", "payment_type": "card",
                                                   "customer": {"email": "Hook@Example.com"}}}
    raw = json.dumps(event).encode()
    bad = client.post("/webhooks/flutterwave", content=raw, headers={"verif-hash": "nope"})
    assert bad.status_code == 401

    good = client.post("/webhooks/flutterwave", content=raw, headers={"verif-hash": secret})
    assert good.status_code == 200
    with app.state.pool.connection() as conn:
        row = conn.execute("select status, customer_email, provider from transactions where reference = 'PSK_hook'").fetchone()
        assert row["status"] == "Successful" and row["customer_email"] == "hook@example.com"
        assert row["provider"] == "flutterwave"


def test_later_verify_attaches_order_to_webhook_transaction(client, app, shop):
    ref = "PSK_hook_then_verify"
    total = expected_total(12000, 1500)
    secret = get_settings().flutterwave_secret_hash
    raw = json.dumps({"event": "charge.completed", "data": {"id": 5, "tx_ref": ref, "status": "successful",
                                                            "amount": total, "currency": "NGN",
                                                            "payment_type": "card",
                                                            "customer": {"email": "ada@example.com"}}}).encode()
    client.post("/webhooks/flutterwave", content=raw, headers={"verif-hash": secret})
    app.state.flutterwave.payments[ref] = paid(total)
    res = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"]))
    assert res.status_code == 200
    with app.state.pool.connection() as conn:
        assert conn.execute("select order_id is not null as linked from transactions where reference = %s",
                            (ref,)).fetchone()["linked"] is True


def test_guest_tracking_needs_the_token_and_hides_contact_details(client, app, shop):
    ref = "PSK_track"
    app.state.flutterwave.payments[ref] = paid(expected_total(12000, 1500))
    res = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"]))
    order_number, token = res.json()["order"]["orderNumber"], res.json()["trackingToken"]

    ok = client.get(f"/orders/track/{order_number}", params={"token": token})
    assert ok.status_code == 200
    body = ok.json()["order"]
    assert body["status"] == "Paid" and body["items"][0]["productName"] == "Blush Quilted Purse"
    assert "email" not in body and "phone" not in body and "note" not in body

    assert client.get(f"/orders/track/{order_number}", params={"token": "wrong"}).status_code == 404
    assert client.get(f"/orders/track/{order_number}").status_code == 404


def test_unverified_customer_cannot_check_out(client, app, shop, make_client):
    client.post("/auth/register", json={"fullName": "Ada Lovelace", "email": "ada@example.com",
                                        "password": "correct-horse-battery"})
    res = client.post("/checkout/validate", json={"items": [item(shop["product_id"])], "deliveryType": "pickup"})
    assert res.status_code == 403
    assert "confirm your email" in res.json()["error"]


def test_admin_status_change_emails_customer_and_keeps_history(client, app, shop):
    ref = "PSK_status"
    app.state.flutterwave.payments[ref] = paid(expected_total(12000, 1500))
    order = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"])).json()["order"]
    res = shop["admin"].post(f"/admin/orders/{order['orderNumber']}/status", json={
        "status": "Shipped", "publicMessage": "Dispatched with GIGL, tracking GL-123.",
    })
    assert res.status_code == 200, res.text
    assert res.json()["order"]["status"] == "Shipped"
    assert any(m["to"] == "ada@example.com" and "Shipped" in m["subject"] for m in app.state.mailer.outbox)
    with app.state.pool.connection() as conn:
        history = conn.execute("select to_status from order_status_history order by created_at").fetchall()
        assert [h["to_status"] for h in history] == ["Paid", "Shipped"]


def test_unknown_order_status_is_rejected(client, app, shop):
    ref = "PSK_status_bad"
    app.state.flutterwave.payments[ref] = paid(expected_total(12000, 1500))
    order = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"])).json()["order"]
    res = shop["admin"].post(f"/admin/orders/{order['orderNumber']}/status", json={"status": "Teleported"})
    assert res.status_code == 400


def test_payment_for_another_order_is_rejected(client, app, shop):
    """A genuine payment for one reference cannot unlock an order with a different reference."""
    total = expected_total(12000, 1500)
    app.state.flutterwave.payments["PSK_other_order"] = paid(total)
    res = client.post("/checkout/verify", json=verify_body("PSK_my_order", shop["product_id"]))
    assert res.status_code == 400 and "does not match your order" in res.json()["error"]
    with app.state.pool.connection() as conn:
        assert conn.execute("select 1 from orders where reference = 'PSK_my_order'").fetchone() is None


def test_someone_else_with_the_reference_cannot_see_the_order(client, app, shop):
    """A reference on its own does not open an order: the buyer's email or sign-in is needed."""
    ref = "PSK_private_1"
    total = expected_total(12000, 1500)
    app.state.flutterwave.payments[ref] = paid(total)
    placed = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"]))
    assert placed.status_code == 200, placed.text
    order_number = placed.json()["order"]["orderNumber"]

    # Same reference, different email, no sign-in: refused, and no order details are returned.
    snoop = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"], email="mallory@example.com"))
    assert snoop.status_code == 404
    assert order_number not in snoop.text
    assert "ada@example.com" not in snoop.text

    # The buyer's own email still gets the order back.
    retry = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"]))
    assert retry.status_code == 200 and retry.json()["order"]["orderNumber"] == order_number

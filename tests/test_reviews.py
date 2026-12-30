"""Reviews: only after delivery, moderated by admin, rating recalculated from approved reviews."""
from tests.conftest import paid
from tests.helpers import expected_total, verify_body


def _delivered_order(client, app, shop, ref="PSK_review"):
    app.state.flutterwave.payments[ref] = paid(expected_total(12000, 1500))
    order = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"])).json()["order"]
    shop["admin"].post(f"/admin/orders/{order['orderNumber']}/status", json={"status": "Delivered"})
    return order["orderNumber"]


def _review(order_number, **overrides):
    body = {"orderNumber": order_number, "email": "ada@example.com", "authorName": "Ada",
            "rating": 5, "text": "The strap feels sturdy and the colour is lovely.", "photos": []}
    body.update(overrides)
    return body


def test_review_needs_a_delivered_order_for_this_product(client, app, shop):
    ref = "PSK_not_yet"
    app.state.flutterwave.payments[ref] = paid(expected_total(12000, 1500))
    order = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"])).json()["order"]
    res = client.post(f"/products/{shop['product_id']}/reviews", json=_review(order["orderNumber"]))
    assert res.status_code == 403  # order is only Paid, not Delivered


def test_review_wrong_email_is_refused(client, app, shop):
    number = _delivered_order(client, app, shop)
    res = client.post(f"/products/{shop['product_id']}/reviews", json=_review(number, email="someone@else.com"))
    assert res.status_code == 403


def test_review_is_pending_until_approved_then_counts_in_rating(client, app, shop, make_client):
    number = _delivered_order(client, app, shop)
    res = client.post(f"/products/{shop['product_id']}/reviews", json=_review(number))
    assert res.status_code == 201, res.text
    review_id = res.json()["review"]["id"]
    assert res.json()["review"]["status"] == "Pending"

    shop_view = make_client()
    assert shop_view.get(f"/products/{shop['product_id']}/reviews").json()["reviews"] == []
    product = shop_view.get(f"/products/{shop['product_id']}").json()["product"]
    assert product["ratingCount"] == 0

    approved = shop["admin"].put(f"/admin/reviews/{review_id}", json={"status": "Approved", "reply": "Thank you Ada!"})
    assert approved.status_code == 200, approved.text
    assert approved.json()["review"]["reply"] == "Thank you Ada!"

    listed = shop_view.get(f"/products/{shop['product_id']}/reviews").json()["reviews"]
    assert len(listed) == 1 and listed[0]["rating"] == 5
    product = shop_view.get(f"/products/{shop['product_id']}").json()["product"]
    assert product["ratingCount"] == 1 and product["ratingAverage"] == 5.0


def test_hiding_a_review_removes_it_from_the_average(client, app, shop, make_client):
    number = _delivered_order(client, app, shop)
    review_id = client.post(f"/products/{shop['product_id']}/reviews", json=_review(number)).json()["review"]["id"]
    shop["admin"].put(f"/admin/reviews/{review_id}", json={"status": "Approved"})
    shop["admin"].put(f"/admin/reviews/{review_id}", json={"status": "Hidden"})
    product = make_client().get(f"/products/{shop['product_id']}").json()["product"]
    assert product["ratingCount"] == 0 and product["ratingAverage"] == 0


def test_one_review_per_product_per_order(client, app, shop):
    number = _delivered_order(client, app, shop)
    assert client.post(f"/products/{shop['product_id']}/reviews", json=_review(number)).status_code == 201
    again = client.post(f"/products/{shop['product_id']}/reviews", json=_review(number))
    assert again.status_code == 409


def test_review_rating_must_be_one_to_five(client, app, shop):
    number = _delivered_order(client, app, shop)
    res = client.post(f"/products/{shop['product_id']}/reviews", json=_review(number, rating=9))
    assert res.status_code == 422


def test_admin_review_list_needs_sign_in(client, app, shop):
    assert client.get("/admin/reviews").status_code == 401
    assert "reviews" in shop["admin"].get("/admin/reviews").json()

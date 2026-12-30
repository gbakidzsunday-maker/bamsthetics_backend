"""Shipping locations and weight-based fees, end to end through checkout."""
from tests.helpers import product_payload, upload_photo


def addr(city="Ibadan", state="Oyo"):
    return {"street": "5 Market Road", "landmark": "", "city": city, "state": state}


def quote(client, product_id, qty=1, city="Ibadan", state="Oyo", delivery="delivery", variant="Blush"):
    return client.post("/checkout/validate", json={
        "items": [{"productId": product_id, "variant": variant, "quantity": qty}],
        "deliveryType": delivery,
        "addressFields": addr(city, state),
    })


def location(**overrides):
    body = {
        "name": "Kwara Express", "area": "Ilorin", "eta": "2 days",
        "states": ["kwara"], "cities": [], "isCatchAll": False, "priority": 40, "active": True,
        "bands": [{"maxWeightGrams": 2000, "feeNaira": 2600},
                  {"maxWeightGrams": 5000, "feeNaira": 3800},
                  {"maxWeightGrams": None, "feeNaira": 5200}],
    }
    body.update(overrides)
    return body


def add_product(admin, url, weight, price=10000, variants=None):
    body = product_payload(images=[url], priceNaira=price, weightGrams=weight, variants=variants or [])
    res = admin.post("/admin/products", json=body)
    assert res.status_code == 201, res.text
    return res.json()["product"]["id"]


# ---------- seeded locations ----------

def test_seeded_locations_give_the_original_flat_fees(shop, client):
    pid = shop["product_id"]
    assert quote(client, pid, city="Abeokuta", state="Ogun").json()["deliveryFeeNaira"] == 1500
    assert quote(client, pid, city="Sagamu", state="Ogun").json()["deliveryFeeNaira"] == 2500
    assert quote(client, pid, city="Ikeja", state="Lagos").json()["deliveryFeeNaira"] == 3500
    assert quote(client, pid, city="Kano", state="Kano").json()["deliveryFeeNaira"] == 4500


def test_city_rule_beats_state_rule(shop, client):
    data = quote(client, shop["product_id"], city="Abeokuta", state="Ogun").json()
    assert data["deliveryZone"] == "Within Abeokuta"


def test_pickup_is_free_whatever_the_weight(shop, client, make_client):
    heavy = add_product(shop["admin"], upload_photo(shop["admin"]).json()["url"], weight=9000)
    data = quote(client, heavy, qty=5, delivery="pickup", variant="").json()
    assert data["deliveryFeeNaira"] == 0 and data["deliveryZone"] == "Abeokuta Studio Pickup"


# ---------- weight drives the fee ----------

def test_fee_rises_with_order_weight_within_a_location(shop, client):
    admin = shop["admin"]
    url = upload_photo(admin).json()["url"]
    light = add_product(admin, url, weight=1000)
    heavy = add_product(admin, url, weight=2600)
    admin.put(f"/admin/shipping-locations/{_location_id(admin, 'Ogun State Express')}", json=location(
        name="Ogun State Express", states=["ogun"], cities=[], priority=50,
        bands=[{"maxWeightGrams": 2000, "feeNaira": 2500},
               {"maxWeightGrams": 5000, "feeNaira": 3500},
               {"maxWeightGrams": None, "feeNaira": 5000}]))

    def fee(pid, qty):
        return quote(client, pid, qty=qty, city="Sagamu", state="Ogun", variant="").json()["deliveryFeeNaira"]

    assert fee(light, 1) == 2500   # 1000 g
    assert fee(light, 2) == 2500   # 2000 g, the band limit is inclusive
    assert fee(light, 3) == 3500   # 3000 g
    assert fee(heavy, 2) == 5000   # 5200 g, open-ended band


def test_order_weight_is_the_sum_over_all_lines_and_quantities(shop, client):
    admin = shop["admin"]
    url = upload_photo(admin).json()["url"]
    a = add_product(admin, url, weight=1500)
    body = {"items": [{"productId": a, "variant": "", "quantity": 2},
                      {"productId": shop["product_id"], "variant": "Blush", "quantity": 1}],
            "deliveryType": "delivery", "addressFields": addr("Sagamu", "Ogun")}
    data = client.post("/checkout/validate", json=body).json()
    assert data["deliveryWeightGrams"] == 1500 * 2 + 500  # the seeded Blush product is 500 g


def test_product_weight_must_be_positive(shop):
    res = shop["admin"].post("/admin/products", json=product_payload(
        images=[upload_photo(shop["admin"]).json()["url"]], weightGrams=0))
    assert res.status_code == 422


def test_product_weight_round_trips_in_the_shop(shop, make_client):
    pid = add_product(shop["admin"], upload_photo(shop["admin"]).json()["url"], weight=1250)
    assert make_client().get(f"/products/{pid}").json()["product"]["weightGrams"] == 1250


def _location_id(admin, name):
    return next(l["id"] for l in admin.get("/admin/shipping-locations").json()["locations"] if l["name"] == name)


# ---------- admin creates and edits locations ----------

def test_admin_creates_a_location_and_checkout_uses_it(shop, client):
    admin = shop["admin"]
    before = quote(client, shop["product_id"], city="Ilorin", state="Kwara").json()
    assert before["deliveryFeeNaira"] == 4500  # falls to the catch-all

    res = admin.post("/admin/shipping-locations", json=location())
    assert res.status_code == 201, res.text
    assert res.json()["location"]["bands"][0] == {"position": 0, "maxWeightGrams": 2000, "feeNaira": 2600}

    assert quote(client, shop["product_id"], city="Ilorin", state="Kwara").json()["deliveryFeeNaira"] == 2600


def test_admin_edits_bands_and_the_fee_changes_immediately(shop, client):
    admin = shop["admin"]
    lid = admin.post("/admin/shipping-locations", json=location()).json()["location"]["id"]
    admin.put(f"/admin/shipping-locations/{lid}", json=location(bands=[{"maxWeightGrams": None, "feeNaira": 1000}]))
    assert quote(client, shop["product_id"], city="Ilorin", state="Kwara").json()["deliveryFeeNaira"] == 1000


def test_disabled_location_is_hidden_from_the_shop_but_visible_to_admin(shop, make_client):
    admin = shop["admin"]
    lid = admin.post("/admin/shipping-locations", json=location(active=False)).json()["location"]["id"]
    public = make_client().get("/shipping-locations").json()["locations"]
    assert all(l["id"] != lid for l in public)
    admin_view = admin.get("/admin/shipping-locations").json()["locations"]
    assert any(l["id"] == lid and l["active"] is False for l in admin_view)


def test_deleting_a_location_sends_its_addresses_to_the_catch_all(shop, client):
    admin = shop["admin"]
    lid = admin.post("/admin/shipping-locations", json=location()).json()["location"]["id"]
    assert admin.delete(f"/admin/shipping-locations/{lid}").json() == {"ok": True}
    assert quote(client, shop["product_id"], city="Ilorin", state="Kwara").json()["deliveryFeeNaira"] == 4500


def test_no_catch_all_means_unserved_addresses_are_refused(shop, client):
    admin = shop["admin"]
    catch_all = _location_id(admin, "Nationwide Waybill")
    admin.delete(f"/admin/shipping-locations/{catch_all}")
    res = quote(client, shop["product_id"], city="Kano", state="Kano")
    assert res.status_code == 400
    assert "do not deliver to Kano" in res.json()["error"]


def test_location_needs_a_match_rule_or_catch_all(shop):
    res = shop["admin"].post("/admin/shipping-locations", json=location(states=[], cities=[], isCatchAll=False))
    assert res.status_code == 400 and "state or city" in res.json()["error"]


def test_last_band_must_be_open_ended(shop):
    bad = location(bands=[{"maxWeightGrams": 2000, "feeNaira": 2600}])
    assert shop["admin"].post("/admin/shipping-locations", json=bad).status_code == 400


def test_band_limits_must_increase(shop):
    bad = location(bands=[{"maxWeightGrams": 5000, "feeNaira": 1}, {"maxWeightGrams": 2000, "feeNaira": 2},
                          {"maxWeightGrams": None, "feeNaira": 3}])
    res = shop["admin"].post("/admin/shipping-locations", json=bad)
    assert res.status_code == 400 and "increase" in res.json()["error"]


def test_only_the_last_band_can_be_open_ended(shop):
    bad = location(bands=[{"maxWeightGrams": None, "feeNaira": 1}, {"maxWeightGrams": None, "feeNaira": 2}])
    assert shop["admin"].post("/admin/shipping-locations", json=bad).status_code == 400


def test_fee_cannot_be_negative(shop):
    bad = location(bands=[{"maxWeightGrams": None, "feeNaira": -5}])
    assert shop["admin"].post("/admin/shipping-locations", json=bad).status_code == 422


def test_shipping_routes_need_an_admin_session(client, shop):
    assert client.post("/admin/shipping-locations", json=location()).status_code == 401
    assert client.get("/admin/shipping-locations").status_code == 401


def test_order_records_its_shipping_weight(shop, client, app):
    from tests.conftest import paid
    from tests.helpers import verify_body

    pid = add_product(shop["admin"], upload_photo(shop["admin"]).json()["url"], weight=1800)
    q = quote(client, pid, qty=1, city="Abeokuta", state="Ogun", variant="").json()
    ref = "PSK_weight"
    app.state.flutterwave.payments[ref] = paid(q["totalNaira"])
    body = verify_body(ref, pid, items=[{"productId": pid, "variant": "", "quantity": 1}])
    order = client.post("/checkout/verify", json=body).json()["order"]
    assert order["shippingWeightGrams"] == 1800

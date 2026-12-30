"""Endpoints the frontend calls that were missing: shop search, category pages, admin dashboard
screens, bulk actions, discounts and the newsletter export."""
from tests.conftest import paid
from tests.helpers import expected_total, product_payload, upload_photo, verify_body


def _make_product(admin, url, name, price, category=None, visible=True, weight=500, variants=None):
    body = product_payload(name=name, priceNaira=price, images=[url], visible=visible, weightGrams=weight,
                           variants=variants or [])
    if category:
        body["categorySlug"] = category
        body["categories"] = [category]
    res = admin.post("/admin/products", json=body)
    assert res.status_code == 201, res.text
    return res.json()["product"]["id"]


def _delivered_order(client, app, shop, ref):
    """A paid, then delivered, order. Guests also get a tracking token back (logged-in customers do not)."""
    total = expected_total(12000, 1500)
    app.state.flutterwave.payments[ref] = paid(total)
    body = client.post("/checkout/verify", json=verify_body(ref, shop["product_id"])).json()
    shop["admin"].post(f"/admin/orders/{body['order']['orderNumber']}/status", json={"status": "Delivered"})
    return body["order"], body.get("trackingToken")


# ---------- shop search and categories ----------

def test_search_filters_sorts_and_paginates(shop, make_client):
    admin = shop["admin"]
    url = upload_photo(admin).json()["url"]
    _make_product(admin, url, "Cheap Pouch", 4000, category="bags")
    _make_product(admin, url, "Luxe Tote", 30000, category="bags")
    _make_product(admin, url, "Hidden Clutch", 9000, category="bags", visible=False)
    shop_view = make_client()

    all_items = shop_view.get("/products/search").json()
    names = {p["name"] for p in all_items["products"]}
    assert names == {"Blush Quilted Purse", "Cheap Pouch", "Luxe Tote"}  # hidden product excluded
    assert all_items["total"] == 3 and all_items["hasMore"] is False

    by_price = shop_view.get("/products/search", params={"sort": "price_asc"}).json()["products"]
    assert [p["priceNaira"] for p in by_price] == [4000, 12000, 30000]

    capped = shop_view.get("/products/search", params={"maxPrice": 13000}).json()
    assert {p["name"] for p in capped["products"]} == {"Blush Quilted Purse", "Cheap Pouch"}

    page1 = shop_view.get("/products/search", params={"limit": 2, "page": 1}).json()
    assert len(page1["products"]) == 2 and page1["hasMore"] is True
    page2 = shop_view.get("/products/search", params={"limit": 2, "page": 2}).json()
    assert len(page2["products"]) == 1 and page2["hasMore"] is False


def test_search_by_text_and_category_and_stock(shop, make_client):
    admin = shop["admin"]
    admin.post("/admin/categories", json={"slug": "books", "name": "Books", "visible": True})
    url = upload_photo(admin).json()["url"]
    _make_product(admin, url, "Mini Books Set", 5000, category="books")
    shop_view = make_client()
    assert [p["name"] for p in shop_view.get("/products/search", params={"q": "books"}).json()["products"]] == ["Mini Books Set"]
    in_bags = shop_view.get("/products/search", params={"category": "bags"}).json()["products"]
    assert [p["name"] for p in in_bags] == ["Blush Quilted Purse"]
    assert len(shop_view.get("/products/search", params={"inStock": "true"}).json()["products"]) == 2


def test_header_search_returns_matching_categories_and_products(shop, make_client):
    shop_view = make_client()
    res = shop_view.get("/products/search", params={"q": "bag", "limit": 6}).json()
    assert [c["slug"] for c in res["categories"]] == ["bags"]
    res = shop_view.get("/products/search", params={"q": "purse", "limit": 6}).json()
    assert [p["name"] for p in res["products"]] == ["Blush Quilted Purse"]


def test_category_page_returns_category_and_its_products(shop, make_client):
    res = make_client().get("/categories/bags/products", params={"sort": "newest", "page": 1, "limit": 12})
    assert res.status_code == 200
    body = res.json()
    assert body["category"]["slug"] == "bags" and body["category"]["productCount"] == 1
    assert [p["name"] for p in body["products"]] == ["Blush Quilted Purse"]


def test_hidden_or_missing_category_is_404(shop, make_client):
    shop["admin"].put("/admin/categories/bags", json={"slug": "bags", "name": "Bags", "visible": False})
    assert make_client().get("/categories/bags/products").status_code == 404
    assert make_client().get("/categories/nope/products").status_code == 404


# ---------- guest order tracking by email ----------

def test_guest_can_track_by_order_number_and_email(client, app, shop, make_client):
    order, token = _delivered_order(client, app, shop, "PSK_track_email")
    ok = make_client().get(f"/orders/track/{order['orderNumber']}", params={"email": "ADA@example.com"})
    assert ok.status_code == 200 and ok.json()["order"]["orderNumber"] == order["orderNumber"]
    assert "email" not in ok.json()["order"]
    wrong = make_client().get(f"/orders/track/{order['orderNumber']}", params={"email": "other@example.com"})
    assert wrong.status_code == 404
    token_still_works = make_client().get(f"/orders/track/{order['orderNumber']}", params={"token": token})
    assert token_still_works.status_code == 200


# ---------- admin dashboard ----------

def test_overview_counts_orders_stock_and_failed_emails(client, app, shop):
    admin = shop["admin"]
    _delivered_order(client, app, shop, "PSK_overview")
    data = admin.get("/admin/overview").json()
    assert data["todaysOrdersCount"] == 1
    assert data["todaysSalesNaira"] == expected_total(12000, 1500)
    assert data["waitingToPackCount"] == 0  # the helper delivers the order straight away
    assert data["openComplaintsCount"] == 0 and data["pendingReviewsCount"] == 0
    assert data["failedEmailsCount"] == 0 and data["failedEmailOrders"] == []


def test_overview_flags_low_stock(shop):
    # stock is 5, threshold is 3: not low yet
    assert shop["admin"].get("/admin/overview").json()["lowStockCount"] == 0
    shop["admin"].put("/admin/settings", json={"lowStockThreshold": 5})
    data = shop["admin"].get("/admin/overview").json()
    assert data["lowStockCount"] == 1 and data["lowStockProducts"][0]["name"] == "Blush Quilted Purse"


def test_customers_list_includes_orders_and_complaints(client, app, shop, make_client):
    from tests.helpers import register_and_verify

    register_and_verify(client, app)
    _delivered_order(client, app, shop, "PSK_cust")
    data = shop["admin"].get("/admin/customers", params={"q": "ada"}).json()["customers"]
    assert len(data) == 1
    assert data[0]["email"] == "ada@example.com"
    assert len(data[0]["orders"]) == 1 and "complaints" in data[0]


def test_complaint_admin_list_and_reply(client, app, shop):
    ref = client.post("/complaints", json={"problemType": "Damaged item", "email": "ada@example.com",
                                           "phone": "08012345678", "description": "The strap broke on day one."}).json()["complaint"]["reference"]
    listed = shop["admin"].get("/admin/complaints").json()["complaints"]
    assert [c["reference"] for c in listed] == [ref]
    res = shop["admin"].post(f"/admin/complaints/{ref}/reply", json={"text": "Sorry, we will send a new strap.",
                                                                     "status": "Resolved"})
    assert res.status_code == 200, res.text
    complaint = res.json()["complaint"]
    assert complaint["status"] == "Resolved" and complaint["messages"][-1]["author"] == "admin"
    assert any(m["to"] == "ada@example.com" and "Update on your complaint" in m["subject"] for m in app.state.mailer.outbox)


def test_admin_order_view_has_notes_history_and_shipping(client, app, shop):
    order, _ = _delivered_order(client, app, shop, "PSK_admin_view")
    number = order["orderNumber"]
    note = shop["admin"].post(f"/admin/orders/{number}/notes", json={"text": "Customer asked for a gift box."})
    assert note.status_code == 200
    assert note.json()["order"]["privateNotes"][0]["text"] == "Customer asked for a gift box."
    shop["admin"].post(f"/admin/orders/{number}/status", json={"status": "Shipped", "publicMessage": "On its way"})
    admin_order = shop["admin"].get("/admin/orders").json()["orders"][0]
    assert admin_order["deliveryZoneName"] == "Within Abeokuta"
    assert [h["toStatus"] for h in admin_order["statusHistory"]] == ["Paid", "Delivered", "Shipped"]
    assert "shippingDetails" in admin_order and "emailLog" in admin_order


def test_customer_never_sees_private_notes_or_email_log(client, app, shop, make_client):
    from tests.helpers import register_and_verify

    register_and_verify(client, app)
    order, _ = _delivered_order(client, app, shop, "PSK_private")
    shop["admin"].post(f"/admin/orders/{order['orderNumber']}/notes", json={"text": "internal only"})
    mine = client.get("/me/orders").json()["orders"][0]
    assert "privateNotes" not in mine and "emailLog" not in mine and "statusHistory" not in mine


def test_resend_email_retries_failed_sends(client, app, shop):
    from app.emails import FailingMailer

    real = app.state.mailer
    app.state.mailer = FailingMailer()
    order, _ = _delivered_order(client, app, shop, "PSK_resend")
    app.state.mailer = real
    res = shop["admin"].post(f"/admin/orders/{order['orderNumber']}/resend-email")
    assert res.status_code == 200
    statuses = [e["deliveryStatus"] for e in res.json()["order"]["emailLog"]]
    assert "Failed" not in statuses
    again = shop["admin"].post(f"/admin/orders/{order['orderNumber']}/resend-email")
    assert again.status_code == 409


def test_status_preview_does_not_send(client, app, shop):
    order, _ = _delivered_order(client, app, shop, "PSK_preview")
    before = len(app.state.mailer.outbox)
    res = shop["admin"].get(f"/admin/orders/{order['orderNumber']}/status-preview",
                            params={"status": "Shipped", "courier": "GIGL", "trackingNote": "GL-99"})
    assert res.status_code == 200
    preview = res.json()["preview"]
    assert preview["recipientEmail"] == "ada@example.com" and "Shipped" in preview["subject"]
    assert "GIGL" in preview["body"] and "GL-99" in preview["body"]
    assert len(app.state.mailer.outbox) == before


def test_bulk_status_shipped_needs_courier_and_tracking(client, app, shop):
    order, _ = _delivered_order(client, app, shop, "PSK_bulk")
    bad = shop["admin"].post("/admin/orders/bulk-status", json={
        "orderIds": [order["orderNumber"]], "status": "Shipped", "courier": "", "trackingNote": "", "sendEmail": True})
    assert bad.status_code == 400
    ok = shop["admin"].post("/admin/orders/bulk-status", json={
        "orderIds": [order["orderNumber"]], "status": "Shipped", "courier": "GIGL", "trackingNote": "GL-1",
        "sendEmail": True})
    assert ok.status_code == 200 and ok.json() == {"updatedCount": 1}
    listed = shop["admin"].get("/admin/orders").json()["orders"][0]
    assert listed["status"] == "Shipped" and listed["shippingDetails"]["courier"] == "GIGL"
    assert any(m["to"] == "ada@example.com" and "Shipped" in m["subject"] for m in app.state.mailer.outbox)


def test_bulk_status_skips_unknown_and_unchanged(client, app, shop):
    order, _ = _delivered_order(client, app, shop, "PSK_bulk_skip")
    # Order is already Delivered: asking for Delivered changes nothing, and unknown numbers are skipped.
    res = shop["admin"].post("/admin/orders/bulk-status", json={
        "orderIds": [order["orderNumber"], "BAMNOPE000"], "status": "Delivered", "sendEmail": False})
    assert res.json()["updatedCount"] == 0


# ---------- products and categories ----------

def test_bulk_product_actions(shop, make_client):
    admin = shop["admin"]
    url = upload_photo(admin).json()["url"]
    other = _make_product(admin, url, "Second Purse", 8000)
    pid = shop["product_id"]
    assert admin.post("/admin/products/bulk", json={"productIds": [pid], "action": "hide"}).json() == {"updatedCount": 1}
    assert pid not in [p["id"] for p in make_client().get("/products").json()["products"]]
    admin.post("/admin/products/bulk", json={"productIds": [pid], "action": "show"})
    assert pid in [p["id"] for p in make_client().get("/products").json()["products"]]
    admin.post("/admin/products/bulk", json={"productIds": [other], "action": "sold_out"})
    sold = next(p for p in admin.get("/admin/products").json()["products"] if p["id"] == other)
    assert sold["soldOut"] is True


def test_bulk_change_and_add_category(shop):
    admin = shop["admin"]
    admin.post("/admin/categories", json={"slug": "gifts", "name": "Gifts", "visible": True})
    pid = shop["product_id"]
    bad = admin.post("/admin/products/bulk", json={"productIds": [pid], "action": "add_to_category", "categorySlug": "missing"})
    assert bad.status_code == 400
    admin.post("/admin/products/bulk", json={"productIds": [pid], "action": "add_to_category", "categorySlug": "gifts"})
    assert set(admin.get("/admin/products").json()["products"][0]["categories"]) == {"bags", "gifts"}
    admin.post("/admin/products/bulk", json={"productIds": [pid], "action": "change_category", "categorySlug": "gifts"})
    assert admin.get("/admin/products").json()["products"][0]["categories"] == ["gifts"]


def test_assign_products_move_and_add(shop):
    admin = shop["admin"]
    admin.post("/admin/categories", json={"slug": "gifts", "name": "Gifts", "visible": True})
    pid = shop["product_id"]
    assert admin.post("/admin/categories/gifts/products", json={"productIds": [pid], "mode": "add"}).json() == {"moved": 1}
    assert set(admin.get("/admin/products").json()["products"][0]["categories"]) == {"bags", "gifts"}
    admin.post("/admin/categories/gifts/products", json={"productIds": [pid], "mode": "move"})
    assert admin.get("/admin/products").json()["products"][0]["categories"] == ["gifts"]


def test_reorder_categories_by_id_and_slug(shop):
    admin = shop["admin"]
    admin.post("/admin/categories", json={"slug": "gifts", "name": "Gifts", "visible": True})
    cats = {c["slug"]: c for c in admin.get("/admin/categories").json()["categories"]}
    res = admin.put("/admin/categories/reorder", json={"orderedIds": [cats["gifts"]["id"], "bags"]})
    assert res.status_code == 200, res.text
    order = [c["slug"] for c in admin.get("/admin/categories").json()["categories"]]
    assert order == ["gifts", "bags"]


# ---------- discounts ----------

def test_discount_create_list_update(shop):
    admin = shop["admin"]
    res = admin.post("/admin/discounts", json={"code": "spring15", "type": "percent", "value": 15,
                                               "minSubtotalNaira": 5000, "label": "Spring 15%",
                                               "oneUsePerCustomer": True})
    assert res.status_code == 201, res.text
    assert res.json()["discountCode"]["code"] == "SPRING15"
    listed = admin.get("/admin/discounts").json()["discountCodes"]
    assert "SPRING15" in [d["code"] for d in listed]
    assert admin.post("/admin/discounts", json={"code": "SPRING15", "type": "fixed", "value": 500}).status_code == 409
    paused = admin.put("/admin/discounts/SPRING15", json={"active": False})
    assert paused.json()["discountCode"]["active"] is False


def test_percent_discount_must_be_at_most_100(shop):
    res = shop["admin"].post("/admin/discounts", json={"code": "TOOMUCH", "type": "percent", "value": 150})
    assert res.status_code == 400


def test_free_delivery_discount_is_stored_as_that_type(shop):
    res = shop["admin"].post("/admin/discounts", json={"code": "FREESHIP", "type": "fixed", "value": 0,
                                                       "freeDelivery": True, "label": "Free delivery"})
    assert res.json()["discountCode"]["type"] == "free_delivery"
    assert res.json()["discountCode"]["freeDelivery"] is True


# ---------- newsletter export ----------

def test_newsletter_export_downloads_csv(shop, make_client):
    make_client().post("/newsletter", json={"email": "fan@example.com"})
    res = shop["admin"].get("/admin/newsletter/export.csv")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/csv")
    assert "attachment" in res.headers["content-disposition"]
    assert "fan@example.com" in res.text and res.text.splitlines()[0] == "email,subscribed_at"


def test_order_fields_match_what_the_frontend_reads(client, app, shop):
    order, _ = _delivered_order(client, app, shop, "PSK_shape")
    item = order["items"][0]
    assert item["name"] == "Blush Quilted Purse" and item["variant"] == "Blush"
    assert item["productId"] and item["quantity"] == 1
    assert order["reference"] == "PSK_shape" and "userId" in order and "paystackVerified" in order
    assert order["deliveryZoneName"] == order["deliveryZone"]

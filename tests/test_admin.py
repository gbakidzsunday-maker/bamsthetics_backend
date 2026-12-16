"""Admin sign-in (password + emailed code), uploads, products, categories and orders."""
from tests.helpers import png
from tests.helpers import admin_login, last_email, product_payload, setup_admin, upload_photo


def test_setup_creates_owner_only_once(client):
    setup_admin(client)
    again = client.post("/admin/setup", json={"name": "Second", "email": "x@x.test", "password": "another-password"})
    assert again.status_code == 409


def test_login_needs_password_then_emailed_code(client, app, make_client):
    setup_admin(make_client())
    res = client.post("/admin/login", json={"email": "owner@bamsthetics.test", "password": "owner-password-123"})
    assert res.status_code == 200
    body = res.json()
    assert body["requiresTwoStep"] is True and "challengeToken" in body
    assert "previewCode" not in body  # only shown in local development
    assert "sign-in code is" in last_email(app, "owner@bamsthetics.test")["text"]


def test_wrong_password_is_refused_without_email(client, app, make_client):
    setup_admin(make_client())
    before = len(app.state.mailer.outbox)
    res = client.post("/admin/login", json={"email": "owner@bamsthetics.test", "password": "nope-nope-nope"})
    assert res.status_code == 401
    assert len(app.state.mailer.outbox) == before


def test_wrong_codes_lock_the_challenge(client, app, make_client):
    setup_admin(make_client())
    token = client.post("/admin/login", json={"email": "owner@bamsthetics.test",
                                              "password": "owner-password-123"}).json()["challengeToken"]
    for _ in range(5):
        res = client.post("/admin/login/verify-2fa", json={"challengeToken": token, "code": "000000"})
        assert res.status_code == 401
    res = client.post("/admin/login/verify-2fa", json={"challengeToken": token, "code": "000000"})
    assert res.status_code == 429


def test_correct_code_signs_in_and_logout_signs_out(client, app, make_client):
    setup_admin(make_client())
    session = admin_login(client, app)
    assert session["authenticated"] is True and session["actor"]["role"] == "owner"
    assert client.get("/admin/auth-status").json()["authenticated"] is True
    client.post("/admin/logout")
    assert client.get("/admin/auth-status").json() == {"authenticated": False, "actor": None}


def test_admin_routes_require_sign_in(client):
    assert client.get("/admin/products").status_code == 401
    assert client.post("/admin/categories", json={"slug": "bags", "name": "Bags"}).status_code == 401


def test_upload_accepts_a_real_image_and_returns_public_url(client, app, make_client):
    setup_admin(make_client())
    admin_login(client, app)
    res = upload_photo(client, "products")
    assert res.status_code == 201, res.text
    assert res.json()["url"].startswith("https://supa.test/storage/v1/object/public/store-images/products/")
    assert app.state.uploads and app.state.uploads[-1].startswith("/storage/v1/object/store-images/products/")


def test_upload_rejects_wrong_type_small_size_and_unknown_folder(client, app, make_client):
    setup_admin(make_client())
    admin_login(client, app)
    not_image = client.post("/admin/uploads/images", files={"file": ("a.pdf", b"%PDF-1.4 hi", "application/pdf")},
                            data={"folder": "products"})
    assert not_image.status_code == 415
    small = upload_photo(client, "products", data=png(120, 120))
    assert small.status_code == 422
    bad_folder = upload_photo(client, "secrets")
    assert bad_folder.status_code == 400
    too_big = client.post("/admin/uploads/images",
                          files={"file": ("big.png", b"0" * (5 * 1024 * 1024 + 1), "image/png")},
                          data={"folder": "products"})
    assert too_big.status_code == 413


def _create_category(client, slug="bags", name="Bags"):
    return client.post("/admin/categories", json={"slug": slug, "name": name, "visible": True})


def test_category_crud_and_duplicate_name(client, app, make_client):
    setup_admin(make_client())
    admin_login(client, app)
    assert _create_category(client).status_code == 201
    assert _create_category(client).status_code == 409
    listed = client.get("/admin/categories").json()["categories"]
    assert listed[0]["slug"] == "bags" and listed[0]["productCount"] == 0
    assert client.delete("/admin/categories/bags").json() == {"ok": True}


def test_product_with_stock_appears_in_shop(client, app, make_client):
    setup_admin(make_client())
    admin_login(client, app)
    _create_category(client)
    url = upload_photo(client).json()["url"]
    body = product_payload(images=[url], variants=["Blush"], variantStock={"Blush": 5})
    res = client.post("/admin/products", json=body)
    assert res.status_code == 201, res.text
    product = res.json()["product"]
    assert product["image"] == url and product["variants"] == ["Blush"] and product["stock"] == 5

    shop = make_client().get("/products").json()["products"]
    assert [p["name"] for p in shop] == ["Blush Quilted Purse"]
    assert make_client().get(f"/products/{product['id']}").json()["product"]["priceNaira"] == 12000


def test_hidden_product_is_not_public(client, app, make_client):
    setup_admin(make_client())
    admin_login(client, app)
    _create_category(client)
    url = upload_photo(client).json()["url"]
    product = client.post("/admin/products", json=product_payload(images=[url], visible=False)).json()["product"]
    assert make_client().get("/products").json()["products"] == []
    assert make_client().get(f"/products/{product['id']}").status_code == 404
    assert len(client.get("/admin/products").json()["products"]) == 1


def test_product_images_must_come_from_our_uploader(client, app, make_client):
    setup_admin(make_client())
    admin_login(client, app)
    _create_category(client)
    res = client.post("/admin/products", json=product_payload(images=["https://evil.example.com/a.jpg"]))
    assert res.status_code == 400


def test_option_variants_keep_stable_ids_across_saves(client, app, make_client):
    setup_admin(make_client())
    admin_login(client, app)
    _create_category(client)
    url = upload_photo(client).json()["url"]
    body = product_payload(
        images=[url],
        options=[{"name": "Colour", "values": ["Pink", "Brown"]}],
        optionVariants=[{"id": "ov_1", "options": {"Colour": "Pink"}, "priceNaira": None, "stock": 3, "image": ""}],
    )
    product = client.post("/admin/products", json=body).json()["product"]
    first_id = product["optionVariants"][0]["id"]
    assert first_id.endswith(":ov_1")
    # Save the product again with the id the admin form received.
    body["optionVariants"] = [{**body["optionVariants"][0], "id": first_id, "stock": 4}]
    again = client.put(f"/admin/products/{product['id']}", json=body).json()["product"]
    assert again["optionVariants"][0]["id"] == first_id
    assert again["optionVariants"][0]["stock"] == 4


def test_deleting_product_removes_its_photos_from_storage(client, app, make_client):
    setup_admin(make_client())
    admin_login(client, app)
    _create_category(client)
    url = upload_photo(client).json()["url"]
    product = client.post("/admin/products", json=product_payload(images=[url])).json()["product"]
    assert client.delete(f"/admin/products/{product['id']}").json() == {"ok": True}
    assert any(isinstance(x, tuple) and x[0] == "deleted" and "products/" in x[1] for x in app.state.uploads)

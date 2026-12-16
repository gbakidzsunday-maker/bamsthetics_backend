"""Signed-in customer features and complaints."""
from tests.helpers import png
from tests.helpers import PASSWORD, register_and_verify, token_from


def test_profile_update_and_phone_validation(client, app):
    register_and_verify(client, app)
    res = client.put("/me", json={"fullName": "Ada K. Lovelace", "phone": "08098765432",
                                  "homeAddress": {"street": "1 Road", "landmark": "", "city": "Abeokuta", "state": "Ogun"}})
    assert res.status_code == 200
    user = res.json()["user"]
    assert user["fullName"] == "Ada K. Lovelace" and user["homeAddress"]["city"] == "Abeokuta"
    assert client.put("/me", json={"phone": "12345"}).status_code == 400


def test_change_password_needs_current_password(client, app, make_client):
    register_and_verify(client, app)
    assert client.post("/me/change-password", json={"currentPassword": "wrong-one", "newPassword": "brand-new-pass"}).status_code == 400
    ok = client.post("/me/change-password", json={"currentPassword": PASSWORD, "newPassword": "brand-new-pass"})
    assert ok.status_code == 200
    assert make_client().post("/auth/login", json={"email": "ada@example.com", "password": "brand-new-pass"}).status_code == 200


def test_addresses_first_is_default_and_can_be_switched(client, app):
    register_and_verify(client, app)
    first = client.post("/me/addresses", json={"label": "Home", "street": "1 Road", "city": "Abeokuta", "state": "Ogun"}).json()["addresses"]
    assert first[0]["isDefault"] is True
    second = client.post("/me/addresses", json={"label": "Work", "street": "9 Street", "city": "Lagos", "state": "Lagos"}).json()["addresses"]
    work_id = next(a["id"] for a in second if a["label"] == "Work")
    switched = client.post(f"/me/addresses/{work_id}/default").json()["addresses"]
    assert next(a for a in switched if a["id"] == work_id)["isDefault"] is True
    after_delete = client.delete(f"/me/addresses/{work_id}").json()["addresses"]
    assert all(a["id"] != work_id for a in after_delete)


def test_wishlist_add_remove_and_merge_ignores_unknown_ids(client, app):
    register_and_verify(client, app)
    fake = "11111111-1111-1111-1111-111111111111"
    assert client.post(f"/me/wishlist/{fake}").status_code == 404
    merged = client.post("/me/wishlist/merge", json={"productIds": [fake, "not-a-uuid"]})
    assert merged.status_code == 200 and merged.json()["wishlist"] == []


def test_email_change_needs_the_link_not_a_button(client, app):
    register_and_verify(client, app)
    res = client.put("/me", json={"email": "ada.new@example.com"})
    assert res.json()["emailPending"] is True
    # The 'Confirm email change now' button only resends the link; it does not switch the address.
    resent = client.post("/me/confirm-email")
    assert resent.status_code == 200
    assert resent.json()["user"]["email"] == "ada@example.com"
    assert resent.json()["user"]["pendingEmail"] == "ada.new@example.com"

    token = token_from(app, "ada.new@example.com")
    confirmed = client.post("/auth/confirm-email", json={"token": token})
    assert confirmed.json()["user"]["email"] == "ada.new@example.com"
    assert confirmed.json()["user"]["pendingEmail"] == ""


def test_email_change_to_taken_address_is_refused(client, app, make_client):
    register_and_verify(client, app)
    other = make_client()
    register_and_verify(other, app, email="taken@example.com", name="Other Person")
    res = client.put("/me", json={"email": "taken@example.com"})
    assert res.status_code == 409


def test_notification_settings_are_saved(client, app):
    register_and_verify(client, app)
    res = client.put("/me/settings", json={"orderUpdates": False, "offersAndArrivals": True})
    assert res.json()["user"]["notifications"] == {"orderUpdates": False, "offersAndArrivals": True}


def test_delete_account_needs_password_and_clears_session(client, app, make_client):
    register_and_verify(client, app)
    assert client.request("DELETE", "/me", json={"password": "wrong-pass-here"}).status_code == 400
    assert client.request("DELETE", "/me", json={"password": PASSWORD}).json() == {"ok": True}
    assert client.get("/me").json() == {"user": None}
    assert make_client().post("/auth/login", json={"email": "ada@example.com", "password": PASSWORD}).status_code == 401


def test_my_orders_and_transactions_start_empty(client, app):
    register_and_verify(client, app)
    assert client.get("/me/orders").json() == {"orders": []}
    assert client.get("/me/transactions").json() == {"transactions": []}


# ---------- complaints ----------

def _complaint(**overrides):
    body = {
        "problemType": "Damaged item",
        "orderNumber": "BAM1234567",
        "email": "ada@example.com",
        "phone": "08012345678",
        "description": "The strap came off on the first day of use.",
        "photos": [],
    }
    body.update(overrides)
    return body


def test_complaint_is_saved_and_both_sides_are_emailed(client, app):
    res = client.post("/complaints", json=_complaint())
    assert res.status_code == 201, res.text
    ref = res.json()["complaint"]["reference"]
    assert ref.startswith("CMP-") and res.json()["complaint"]["status"] == "Received"
    assert any(m["to"] == "ada@example.com" and ref in m["text"] for m in app.state.mailer.outbox)
    assert any(m["to"] == "owner@bamsthetics.test" and ref in m["subject"] for m in app.state.mailer.outbox)


def test_complaint_needs_a_real_description(client):
    res = client.post("/complaints", json=_complaint(description="too short"))
    assert res.status_code == 422


def test_customer_sees_and_replies_to_their_complaint(client, app, make_client):
    ref = client.post("/complaints", json=_complaint()).json()["complaint"]["reference"]
    account = make_client()
    register_and_verify(account, app, email="ada@example.com")
    listed = account.get("/me/complaints").json()["complaints"]
    assert [c["reference"] for c in listed] == [ref]
    reply = account.post(f"/me/complaints/{ref}/reply", json={"text": "Here is a photo of the strap."})
    assert reply.status_code == 200
    assert reply.json()["complaint"]["status"] == "In review"
    assert reply.json()["complaint"]["messages"][-1]["author"] == "customer"


def test_photo_upload_is_checked_and_stored(client, app):
    import base64

    good = client.post("/uploads", json={"filename": "strap.png", "mimeType": "image/png",
                                         "dataBase64": base64.b64encode(png(500, 500)).decode()})
    assert good.status_code == 200, good.text
    assert good.json()["url"].startswith("https://supa.test/storage/v1/object/public/complaint-photos/complaints/")

    not_image = client.post("/uploads", json={"filename": "x.png", "mimeType": "image/png",
                                              "dataBase64": base64.b64encode(b"hello world, not a picture").decode()})
    assert not_image.status_code == 415

    broken = client.post("/uploads", json={"filename": "x.png", "mimeType": "image/png", "dataBase64": "!!!not base64!!!"})
    assert broken.status_code == 400

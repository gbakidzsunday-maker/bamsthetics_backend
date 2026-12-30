"""Small helpers shared by the test modules."""
import base64
import io
import re

from PIL import Image

PASSWORD = "correct-horse-battery"


def last_email(app, to: str) -> dict:
    for msg in reversed(app.state.mailer.outbox):
        if msg["to"] == to:
            return msg
    raise AssertionError(f"no email sent to {to}")


def token_from(app, to: str) -> str:
    text = last_email(app, to)["text"]
    match = re.search(r"token=([A-Za-z0-9_\-]+)", text)
    assert match, text
    return match.group(1)


def otp_from(app, to: str) -> str:
    match = re.search(r"sign-in code is (\d{6})", last_email(app, to)["text"])
    assert match
    return match.group(1)


def register_and_verify(client, app, email="ada@example.com", name="Ada Lovelace"):
    res = client.post("/auth/register", json={
        "fullName": name, "email": email, "phone": "08012345678", "password": PASSWORD,
    })
    assert res.status_code == 201, res.text
    confirm = client.post("/auth/confirm-email", json={"token": token_from(app, email)})
    assert confirm.status_code == 200, confirm.text
    return res.json()["user"]


def setup_admin(client, email="owner@bamsthetics.test"):
    res = client.post("/admin/setup", json={"name": "Owner", "email": email, "password": "owner-password-123"})
    assert res.status_code == 201, res.text
    return res.json()


def admin_login(client, app, email="owner@bamsthetics.test", password="owner-password-123"):
    res = client.post("/admin/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    code = otp_from(app, email)
    res = client.post("/admin/login/verify-2fa", json={"challengeToken": res.json()["challengeToken"], "code": code})
    assert res.status_code == 200, res.text
    return res.json()


def upload_photo(admin_client, folder="products", data: bytes | None = None):
    return admin_client.post(
        "/admin/uploads/images",
        files={"file": ("photo.png", data or png(), "image/png")},
        data={"folder": folder},
    )


def product_payload(**overrides):
    body = {
        "name": "Blush Quilted Purse",
        "categorySlug": "bags",
        "categories": ["bags"],
        "priceNaira": 12000,
        "shortNote": "Soft quilted purse",
        "description": "A small everyday purse.",
        "images": [],
        "image": "",
        "statusNote": "In Stock",
        "variantLabel": "Colour",
        "variants": [],
        "variantStock": {},
        "options": [],
        "optionVariants": [],
        "soldOut": False,
        "featured": False,
        "visible": True,
        "inStock": True,
        "weightGrams": 500,
    }
    body.update(overrides)
    return body


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def png(width: int = 500, height: int = 500, fmt: str = "PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (209, 48, 105)).save(buf, fmt)
    return buf.getvalue()


ADDRESS = {"street": "12 Ibara Road", "landmark": "Near the market", "city": "Abeokuta", "state": "Ogun"}


def item(product_id, qty=1, variant="Blush"):
    return {"productId": product_id, "variant": variant, "quantity": qty}


def expected_total(subtotal, delivery_fee, discount=0, free_delivery=False):
    from app.fees import paystack_fee

    delivery = 0 if free_delivery else delivery_fee
    base = subtotal - discount + delivery
    return base + paystack_fee(base, {
        "customerPaysFee": True, "paystackFeePercent": 0.015, "paystackFeeFlat": 100,
        "paystackFeeFlatWaivedBelow": 2500, "paystackFeeCap": 2000,
    })


def verify_body(reference, product_id, transaction_id="1", **extra):
    body = {
        "reference": reference,
        "transactionId": transaction_id,
        "items": [item(product_id)],
        "customerName": "Ada Lovelace",
        "email": "ada@example.com",
        "phone": "08012345678",
        "recipientName": "Ada Lovelace",
        "recipientPhone": "08012345678",
        "deliveryType": "delivery",
        "addressFields": ADDRESS,
        "note": "Gift wrap please",
        "discountCode": None,
        "payChannel": "Card",
    }
    body.update(extra)
    return body

"""Unit tests: money rules, security helpers, image checks, phone and zone rules."""
import pytest

from app.errors import ApiError
from app.fees import paystack_fee
from app.images import inspect_image
from app.security import codes_match, hash_password, hash_token, new_numeric_code, new_token, verify_password
from app.services.pricing import is_valid_ng_phone
from tests.helpers import png

CFG = {
    "customerPaysFee": True,
    "paystackFeePercent": 0.015,
    "paystackFeeFlat": 100,
    "paystackFeeFlatWaivedBelow": 2500,
    "paystackFeeCap": 2000,
}


# Values produced by calculatePaystackFee() in the frontend (src/data/store.ts), run in Node.
# If these ever differ, the customer sees one fee and is charged another.
FRONTEND_PARITY = {
    0: 0, 1: 1, 500: 8, 999: 16, 1000: 16, 2000: 31, 2499: 140, 2500: 140,
    2501: 140, 5000: 178, 10000: 254, 50000: 863, 100000: 1625, 150000: 2000,
    200000: 2000, 500000: 2000,
}


@pytest.mark.parametrize("base,expected", sorted(FRONTEND_PARITY.items()))
def test_paystack_fee_matches_frontend(base, expected):
    assert paystack_fee(base, CFG) == expected


def test_paystack_fee_can_be_switched_off():
    assert paystack_fee(10000, {**CFG, "customerPaysFee": False}) == 0


def test_paystack_fee_never_exceeds_cap():
    assert paystack_fee(10_000_000, CFG) == 2000


def test_password_hash_roundtrip():
    h = hash_password("a-long-password")
    assert h != "a-long-password"
    assert verify_password(h, "a-long-password")
    assert not verify_password(h, "wrong")
    assert not verify_password("not-a-hash", "anything")


def test_tokens_are_random_and_hashed():
    a, b = new_token(), new_token()
    assert a != b and len(a) >= 40
    assert hash_token(a) != a
    assert hash_token(a) == hash_token(a)


def test_numeric_code_is_six_digits():
    for _ in range(50):
        code = new_numeric_code(6)
        assert len(code) == 6 and code.isdigit()


def test_code_comparison_uses_hash():
    stored = hash_token("123456")
    assert codes_match(stored, "123456")
    assert not codes_match(stored, "654321")


def test_image_accepts_png_and_strips_to_clean_bytes():
    clean, ext, mime = inspect_image(png(500, 500), min_side=400)
    assert (ext, mime) == ("png", "image/png") and clean.startswith(b"\x89PNG")


def test_image_accepts_jpeg_and_webp():
    _, ext, _ = inspect_image(png(500, 500, "JPEG"), min_side=400)
    assert ext == "jpg"
    _, ext, _ = inspect_image(png(500, 500, "WEBP"), min_side=400)
    assert ext == "webp"


def test_image_rejects_small_images_for_products():
    with pytest.raises(ApiError) as exc:
        inspect_image(png(100, 100), min_side=400)
    assert exc.value.status == 422


def test_image_rejects_non_images_by_content():
    with pytest.raises(ApiError) as exc:
        inspect_image(b"%PDF-1.4 this is not an image")
    assert exc.value.status == 415


def test_image_rejects_corrupt_file():
    with pytest.raises(ApiError) as exc:
        inspect_image(png(500, 500)[:200])
    assert exc.value.status == 415


@pytest.mark.parametrize("phone,ok", [
    ("08012345678", True), ("+2348012345678", True), ("0801 234 5678", True),
    ("12345", False), ("0601234567", False), ("", False),
])
def test_nigerian_phone_rule(phone, ok):
    assert is_valid_ng_phone(phone) is ok


def _loc(name, states=(), cities=(), catch_all=False, priority=100):
    return {"id": name, "name": name, "states": list(states), "cities": list(cities),
            "is_catch_all": catch_all, "priority": priority, "bands": []}


@pytest.mark.parametrize("city,state,expected", [
    ("Abeokuta", "Ogun", "Abeokuta"),         # city beats state
    ("Sagamu", "Ogun", "Ogun"),               # state match
    ("Ikeja", "Lagos", "Lagos"),
    ("Kano", "Kano", "Catch-all"),             # nothing else matches
])
def test_location_matching_order(city, state, expected):
    from app.services.shipping import match_location

    locations = [
        _loc("Abeokuta", cities=["abeokuta"], priority=10),
        _loc("Ogun", states=["ogun"], priority=50),
        _loc("Lagos", states=["lagos", "oyo"], priority=50),
        _loc("Catch-all", catch_all=True, priority=900),
    ]
    assert match_location(locations, city, state)["name"] == expected


def test_no_match_without_catch_all():
    from app.services.shipping import match_location

    assert match_location([_loc("Ogun", states=["ogun"])], "Kano", "Kano") is None

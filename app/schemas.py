"""Request bodies. Field names are snake_case in Python and camelCase on the wire."""
from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class Body(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


def _check_email(value: str) -> str:
    value = (value or "").strip()
    if not EMAIL_RE.match(value) or len(value) > 254:
        raise ValueError("Enter a valid email address.")
    return value.lower()


class Address(Body):
    street: str = ""
    landmark: str = ""
    city: str = ""
    state: str = ""


class RegisterIn(Body):
    full_name: str = Field(min_length=2, max_length=120)
    email: str
    phone: str = ""
    password: str = Field(min_length=8, max_length=128)
    prefill_address: Address | None = None

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        return _check_email(v)


class LoginIn(Body):
    email: str
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        return _check_email(v)


class EmailIn(Body):
    email: str

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        return _check_email(v)


class ResetIn(Body):
    token: str = Field(min_length=10, max_length=200)
    new_password: str = Field(min_length=8, max_length=128)


class TokenIn(Body):
    token: str = Field(min_length=10, max_length=200)


class ProfileIn(Body):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    phone: str | None = None
    home_address: Address | None = None
    email: str | None = None


class ChangePasswordIn(Body):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class PasswordIn(Body):
    password: str = Field(min_length=1, max_length=128)


class NotificationsIn(Body):
    order_updates: bool = True
    offers_and_arrivals: bool = False


class AddressIn(Body):
    label: str = ""
    recipient_name: str = ""
    recipient_phone: str = ""
    street: str = Field(min_length=1, max_length=200)
    landmark: str = ""
    city: str = Field(min_length=1, max_length=100)
    state: str = Field(min_length=1, max_length=100)


class WishlistMergeIn(Body):
    product_ids: list[str] = Field(default_factory=list, max_length=200)


class ReasonIn(Body):
    reason: str = Field(default="", max_length=500)


class ComplaintReplyIn(Body):
    text: str = Field(min_length=1, max_length=2000)
    photos: list[str] = Field(default_factory=list, max_length=5)


class PromoIn(Body):
    code: str = Field(min_length=1, max_length=40)
    subtotal_naira: int = Field(ge=0)
    delivery_fee_naira: int = Field(default=0, ge=0)
    email: str = ""


class ItemIn(Body):
    product_id: str
    variant: str = ""
    variant_id: str | None = None
    quantity: int = Field(ge=1, le=20)


class ValidateIn(Body):
    reference: str | None = None
    items: list[ItemIn] = Field(min_length=1, max_length=40)
    delivery_type: str = "delivery"
    address_fields: Address | None = None
    discount_code: str | None = None
    email: str | None = None


class VerifyIn(Body):
    reference: str = Field(min_length=3, max_length=100)
    # Flutterwave transaction id, returned to the browser by the inline checkout.
    transaction_id: str = Field(min_length=1, max_length=40)
    items: list[ItemIn] = Field(min_length=1, max_length=40)
    customer_name: str = Field(min_length=2, max_length=120)
    email: str
    phone: str
    recipient_name: str = ""
    recipient_phone: str = ""
    delivery_type: str = "delivery"
    address_fields: Address | None = None
    note: str = Field(default="", max_length=500)
    discount_code: str | None = None
    pay_channel: str = "Card"

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        return _check_email(v)


class AbandonedIn(Body):
    reference: str = Field(min_length=3, max_length=100)
    email: str = ""
    amount_naira: int = Field(default=0, ge=0)


class ComplaintIn(Body):
    problem_type: str = Field(min_length=2, max_length=60)
    order_number: str = Field(default="", max_length=40)
    email: str
    phone: str = ""
    description: str = Field(min_length=10, max_length=3000)
    photos: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        return _check_email(v)


class UploadIn(Body):
    filename: str = Field(default="image", max_length=200)
    mime_type: str = ""
    data_base64: str = Field(min_length=10)


class AdminSetupIn(Body):
    name: str = Field(min_length=2, max_length=120)
    email: str
    password: str = Field(min_length=10, max_length=128)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        return _check_email(v)


class AdminLoginIn(Body):
    email: str
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        return _check_email(v)


class Verify2faIn(Body):
    challenge_token: str = Field(min_length=10, max_length=200)
    code: str = Field(min_length=6, max_length=6)


class OptionGroupIn(Body):
    name: str = Field(min_length=1, max_length=40)
    values: list[str] = Field(min_length=1, max_length=30)


class OptionVariantIn(Body):
    id: str = Field(min_length=1, max_length=60)
    options: dict[str, str] = Field(default_factory=dict)
    price_naira: int | None = Field(default=None, ge=1)
    stock: int = Field(default=0, ge=0)
    image: str = ""


class ProductIn(Body):
    name: str = Field(min_length=2, max_length=120)
    category_slug: str = ""
    categories: list[str] = Field(default_factory=list, max_length=10)
    price_naira: int = Field(ge=1)
    short_note: str = Field(default="", max_length=300)
    description: str = Field(default="", max_length=5000)
    images: list[str] = Field(default_factory=list, max_length=8)
    image: str = ""
    status_note: str = Field(default="In Stock", max_length=40)
    variant_label: str = Field(default="Option", max_length=40)
    variants: list[str] = Field(default_factory=list, max_length=50)
    variant_stock: dict[str, int] = Field(default_factory=dict)
    options: list[OptionGroupIn] = Field(default_factory=list, max_length=4)
    option_variants: list[OptionVariantIn] = Field(default_factory=list, max_length=200)
    sold_out: bool = False
    featured: bool = False
    visible: bool = True
    in_stock: bool = True
    dimensions: str = Field(default="", max_length=120)
    weight_grams: int = Field(default=500, ge=1, le=50000)


class CategoryIn(Body):
    slug: str = Field(min_length=2, max_length=60, pattern=r"^[a-z0-9-]+$")
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    image: str = ""
    visible: bool = True
    show_when_empty: bool = False
    sort_order: int = 0


class OrderStatusIn(Body):
    status: str = Field(min_length=3, max_length=40)
    reason: str = Field(default="", max_length=500)
    public_message: str = Field(default="", max_length=1000)


ORDER_STATUSES = {
    "Pending payment", "Paid", "Processing", "Shipped", "Ready for pickup",
    "Delivered", "Cancelled", "Refunded",
}


class ReviewIn(Body):
    order_number: str = Field(min_length=3, max_length=40)
    email: str
    author_name: str = Field(min_length=2, max_length=80)
    rating: int = Field(ge=1, le=5)
    text: str = Field(min_length=5, max_length=1000)
    photos: list[str] = Field(default_factory=list, max_length=4)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        return _check_email(v)


class ReviewModerationIn(Body):
    status: str = Field(pattern=r"^(Pending|Approved|Hidden)$")
    reply: str | None = Field(default=None, max_length=1000)


class RefundIn(Body):
    amount_naira: int | None = Field(default=None, ge=1)
    reason: str = Field(default="", max_length=300)


class StaffCreateIn(Body):
    name: str = Field(min_length=2, max_length=120)
    email: str
    password: str = Field(min_length=10, max_length=128)
    role: str = Field(default="staff", pattern=r"^(owner|staff)$")

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        return _check_email(v)


class StaffUpdateIn(Body):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    role: str | None = Field(default=None, pattern=r"^(owner|staff)$")
    active: bool | None = None
    password: str | None = Field(default=None, min_length=10, max_length=128)


class SettingsIn(Body):
    """Only these keys can be changed from the admin area. Ranges protect the fee maths."""
    customer_pays_fee: bool | None = None
    paystack_fee_percent: float | None = Field(default=None, ge=0, le=0.05)
    paystack_fee_flat: int | None = Field(default=None, ge=0, le=1000)
    paystack_fee_flat_waived_below: int | None = Field(default=None, ge=0, le=1_000_000)
    paystack_fee_cap: int | None = Field(default=None, ge=0, le=20_000)
    low_stock_threshold: int | None = Field(default=None, ge=0, le=100)
    return_window_days: int | None = Field(default=None, ge=0, le=90)
    refund_approval_days: int | None = Field(default=None, ge=0, le=30)
    fault_report_hours: int | None = Field(default=None, ge=1, le=720)
    paystack_fee_info_note: str | None = Field(default=None, max_length=300)
    non_returnable_items: str | None = Field(default=None, max_length=500)
    refund_processing_fee: str | None = Field(default=None, max_length=500)


class ZoneUpdateIn(Body):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    area: str | None = Field(default=None, max_length=200)
    fee_naira: int | None = Field(default=None, ge=0, le=100_000)
    eta: str | None = Field(default=None, max_length=80)
    requires_address: bool | None = None


class ShippingBandIn(Body):
    max_weight_grams: int | None = Field(default=None, ge=1, le=100_000)
    fee_naira: int = Field(ge=0, le=500_000)


class ShippingLocationIn(Body):
    name: str = Field(min_length=2, max_length=80)
    area: str = Field(default="", max_length=200)
    eta: str = Field(default="", max_length=80)
    states: list[str] = Field(default_factory=list, max_length=37)
    cities: list[str] = Field(default_factory=list, max_length=100)
    is_catch_all: bool = False
    priority: int = Field(default=100, ge=0, le=1000)
    active: bool = True
    bands: list[ShippingBandIn] = Field(min_length=1, max_length=10)


class OrderNoteIn(Body):
    text: str = Field(min_length=1, max_length=1000)


class ComplaintAdminReplyIn(Body):
    text: str = Field(min_length=1, max_length=2000)
    status: str | None = Field(default=None, pattern=r"^(Received|In review|Awaiting your reply|Resolved|Closed)$")
    order_number: str | None = Field(default=None, max_length=40)


class OrdersBulkIn(Body):
    order_ids: list[str] = Field(min_length=1, max_length=200)  # order numbers, as the admin list selects them
    status: str = Field(min_length=3, max_length=40)
    courier: str = Field(default="", max_length=80)
    tracking_note: str = Field(default="", max_length=200)
    send_email: bool = True


class ProductsBulkIn(Body):
    product_ids: list[str] = Field(min_length=1, max_length=300)
    action: str = Field(pattern=r"^(hide|show|sold_out|change_category|add_to_category)$")
    category_slug: str | None = Field(default=None, max_length=60)


class CategoryAssignIn(Body):
    product_ids: list[str] = Field(min_length=1, max_length=300)
    mode: str = Field(default="move", pattern=r"^(move|add)$")


class ReorderIn(Body):
    ordered_ids: list[str] = Field(min_length=1, max_length=200)


class DiscountCreateIn(Body):
    code: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    type: str = Field(pattern=r"^(percent|fixed|free_delivery)$")
    value: int = Field(default=0, ge=0, le=1_000_000)
    free_delivery: bool = False
    min_subtotal_naira: int = Field(default=0, ge=0, le=10_000_000)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    max_uses: int | None = Field(default=None, ge=1, le=1_000_000)
    one_use_per_customer: bool = False
    label: str = Field(default="", max_length=120)


class DiscountUpdateIn(Body):
    active: bool | None = None
    label: str | None = Field(default=None, max_length=120)
    max_uses: int | None = Field(default=None, ge=1, le=1_000_000)

"""Paystack: verify a transaction, refund it, and check webhook signatures."""
from __future__ import annotations

import hashlib
import hmac

import httpx

from app.errors import ApiError


class Paystack:
    def __init__(self, secret_key: str, base_url: str = "https://api.paystack.co", transport=None):
        self.secret_key = secret_key
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(timeout=20.0, transport=transport)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.secret_key}"}

    def verify(self, reference: str) -> dict:
        """Returns Paystack's `data` object, e.g. {status, amount (kobo), currency, id, channel}."""
        try:
            res = self._client.get(f"{self.base_url}/transaction/verify/{reference}", headers=self._headers())
        except httpx.HTTPError as exc:
            raise ApiError(502, "Payment provider is unavailable. Please try again.") from exc
        if res.status_code == 404:
            raise ApiError(400, "We could not find this payment. Please contact us if you were charged.")
        if res.status_code != 200:
            raise ApiError(502, "Payment provider is unavailable. Please try again.")
        body = res.json()
        if not body.get("status"):
            raise ApiError(400, body.get("message") or "Payment could not be verified.")
        return body.get("data") or {}

    def refund(self, reference: str, amount_kobo: int | None = None) -> dict:
        """Refunds a transaction. Full refund when amount_kobo is None. Returns Paystack's data."""
        payload: dict = {"transaction": reference}
        if amount_kobo is not None:
            payload["amount"] = amount_kobo
        try:
            res = self._client.post(f"{self.base_url}/refund", json=payload, headers=self._headers())
        except httpx.HTTPError as exc:
            raise ApiError(502, "Payment provider is unavailable. Try the refund again shortly.") from exc
        try:
            body = res.json()
        except ValueError:
            body = {}
        if res.status_code not in (200, 201) or not body.get("status"):
            raise ApiError(502, body.get("message") or "Paystack did not accept the refund.")
        return body.get("data") or {}


def webhook_signature_valid(secret_key: str, raw_body: bytes, signature: str | None) -> bool:
    if not secret_key or not signature:
        return False
    expected = hmac.new(secret_key.encode(), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature)

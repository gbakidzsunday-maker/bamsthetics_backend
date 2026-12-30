"""Flutterwave: verify a payment, refund it, and check webhook signatures.

Flutterwave sends `verif-hash` on webhooks; it must equal the secret hash set in the dashboard.
Amounts are in naira (not kobo).
"""
from __future__ import annotations

import hmac

import httpx

from app.errors import ApiError


class Flutterwave:
    def __init__(self, secret_key: str, base_url: str = "https://api.flutterwave.com/v3", transport=None):
        self.secret_key = secret_key
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(timeout=20.0, transport=transport)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.secret_key}"}

    def verify(self, transaction_id: str) -> dict:
        """Returns Flutterwave's `data` object: status, amount (naira), currency, tx_ref, id, payment_type."""
        try:
            res = self._client.get(f"{self.base_url}/transactions/{transaction_id}/verify", headers=self._headers())
        except httpx.HTTPError as exc:
            raise ApiError(502, "Payment provider is unavailable. Please try again.") from exc
        if res.status_code == 404:
            raise ApiError(400, "We could not find this payment. Please contact us if you were charged.")
        if res.status_code != 200:
            raise ApiError(502, "Payment provider is unavailable. Please try again.")
        body = _json(res)
        if body.get("status") != "success":
            raise ApiError(400, body.get("message") or "Payment could not be verified.")
        return body.get("data") or {}

    def refund(self, transaction_id: str, amount_naira: int | None = None) -> dict:
        """Refunds a transaction. Full refund when amount_naira is None. Returns Flutterwave's data."""
        payload: dict = {}
        if amount_naira is not None:
            payload["amount"] = amount_naira
        try:
            res = self._client.post(
                f"{self.base_url}/transactions/{transaction_id}/refund", json=payload, headers=self._headers()
            )
        except httpx.HTTPError as exc:
            raise ApiError(502, "Payment provider is unavailable. Try the refund again shortly.") from exc
        body = _json(res)
        if res.status_code not in (200, 201) or body.get("status") != "success":
            raise ApiError(502, body.get("message") or "Flutterwave did not accept the refund.")
        return body.get("data") or {}


def _json(res: httpx.Response) -> dict:
    try:
        body = res.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def webhook_signature_valid(secret_hash: str, signature: str | None) -> bool:
    if not secret_hash or not signature:
        return False
    return hmac.compare_digest(secret_hash, signature)

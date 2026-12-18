"""Supabase Storage over its REST API (service role key, server side only)."""
from __future__ import annotations

import httpx

from app.errors import ApiError


class Storage:
    def __init__(self, base_url: str, service_key: str, transport=None):
        self.base_url = base_url.rstrip("/")
        self.service_key = service_key
        self._client = httpx.Client(
            timeout=30.0,
            transport=transport,
            headers={"Authorization": f"Bearer {service_key}", "apikey": service_key},
        )

    def public_url(self, bucket: str, path: str) -> str:
        return f"{self.base_url}/storage/v1/object/public/{bucket}/{path}"

    def public_prefix(self, bucket: str) -> str:
        return f"{self.base_url}/storage/v1/object/public/{bucket}/"

    def upload(self, bucket: str, path: str, data: bytes, content_type: str) -> str:
        try:
            res = self._client.post(
                f"{self.base_url}/storage/v1/object/{bucket}/{path}",
                content=data,
                headers={"Content-Type": content_type, "x-upsert": "false"},
            )
        except httpx.HTTPError as exc:
            print(f"[storage] upload unreachable ({bucket}/{path}): {exc!r}", flush=True)
            raise ApiError(502, "Image storage is unreachable. Please try again.") from exc
        if res.status_code not in (200, 201):
            print(f"[storage] upload rejected ({bucket}/{path}): {res.status_code} {res.text}", flush=True)
            raise ApiError(502, "Image storage rejected the upload. Please try again.")
        return self.public_url(bucket, path)

    def list_folder(self, bucket: str, folder: str, page: int = 1000) -> list[dict]:
        """All files directly inside `folder`, as {name, created_at}. Pages through the results."""
        out: list[dict] = []
        offset = 0
        while True:
            try:
                res = self._client.post(
                    f"{self.base_url}/storage/v1/object/list/{bucket}",
                    json={"prefix": folder, "limit": page, "offset": offset},
                )
            except httpx.HTTPError as exc:
                raise ApiError(502, "Image storage is unreachable.") from exc
            if res.status_code != 200:
                raise ApiError(502, "Image storage rejected the listing.")
            batch = [o for o in res.json() if o.get("name")]
            out.extend({"name": f"{folder}/{o['name']}", "created_at": o.get("created_at")} for o in batch)
            if len(batch) < page:
                return out
            offset += page

    def delete(self, bucket: str, paths: list[str]) -> None:
        if not paths:
            return
        try:
            self._client.request(
                "DELETE", f"{self.base_url}/storage/v1/object/{bucket}", json={"prefixes": paths}
            )
        except httpx.HTTPError:
            # Best effort: a leftover file is cleaned up by the nightly job later.
            pass

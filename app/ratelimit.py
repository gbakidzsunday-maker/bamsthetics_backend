"""Small in-memory sliding-window rate limiter (per process)."""
import threading
import time
from collections import defaultdict, deque

from fastapi import Request

from app.config import get_settings
from app.errors import ApiError

_lock = threading.Lock()
_hits: dict[str, deque] = defaultdict(deque)


def reset() -> None:
    with _lock:
        _hits.clear()


def limit(bucket: str, max_hits: int, window_seconds: int):
    """FastAPI dependency factory. Keyed by client IP and bucket name."""

    def dependency(request: Request) -> None:
        if not get_settings().rate_limit_enabled:
            return
        ip = request.client.host if request.client else "unknown"
        key = f"{bucket}:{ip}"
        now = time.monotonic()
        with _lock:
            q = _hits[key]
            while q and now - q[0] > window_seconds:
                q.popleft()
            if len(q) >= max_hits:
                raise ApiError(429, "Too many attempts. Please try again in a few minutes.")
            q.append(now)

    return dependency

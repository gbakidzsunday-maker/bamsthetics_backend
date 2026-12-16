"""Passwords, random tokens, one-time codes and cookies."""
import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Response

from app.config import get_settings

_hasher = PasswordHasher()

SESSION_COOKIE = "bams_session"
ADMIN_COOKIE = "bams_admin"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Keyed hash (HMAC-SHA256). Raw tokens are never stored."""
    key = get_settings().token_secret.encode()
    return hmac.new(key, token.encode(), hashlib.sha256).hexdigest()


def new_numeric_code(digits: int = 6) -> str:
    return f"{secrets.randbelow(10**digits):0{digits}d}"


def codes_match(expected_hash: str, candidate: str) -> bool:
    return hmac.compare_digest(expected_hash, hash_token(candidate))


def set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    s = get_settings()
    response.set_cookie(
        key=name,
        value=value,
        max_age=max_age,
        httponly=True,
        secure=s.cookie_secure,
        samesite=s.cookie_samesite,
        path="/",
    )


def clear_cookie(response: Response, name: str) -> None:
    s = get_settings()
    response.delete_cookie(key=name, path="/", secure=s.cookie_secure, samesite=s.cookie_samesite)

"""Passwords, API tokens, IP hashing and signed session cookies.

All secrets are handled as hashes: we can verify them but never recover them.
"""

import hashlib
import hmac
import secrets
import time
from functools import lru_cache

import bcrypt
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.core.config import get_settings

BCRYPT_COST = 12
MAX_PASSWORD_BYTES = 72  # bcrypt ignores/rejects anything longer


def hash_password(password: str) -> str:
    data = password.encode()
    if len(data) > MAX_PASSWORD_BYTES:
        raise ValueError("password too long")
    return bcrypt.hashpw(data, bcrypt.gensalt(rounds=BCRYPT_COST)).decode()


def verify_password(password: str, password_hash: str) -> bool:
    data = password.encode()
    if len(data) > MAX_PASSWORD_BYTES:
        return False
    try:
        return bcrypt.checkpw(data, password_hash.encode())
    except ValueError:  # malformed hash
        return False


@lru_cache
def dummy_password_hash() -> str:
    """A real bcrypt hash used to burn the same time when the email doesn't exist."""
    return hash_password("not-a-real-password")


def generate_api_token() -> tuple[str, str, str]:
    """Return (plain, sha256_hex, prefix). Only the hash and prefix are stored."""
    plain = "tg_" + secrets.token_urlsafe(32)
    return plain, hash_token(plain), plain[:10]


def hash_token(plain: str) -> str:
    """sha256 is fine here (not bcrypt): the token has 256 bits of randomness, so it
    can't be brute-forced, and we need a fast, indexable lookup on every request."""
    return hashlib.sha256(plain.encode()).hexdigest()


def hash_ip(ip: str, secret: str | None = None) -> str:
    """HMAC the IP with the server secret so raw IPs are never stored."""
    key = (secret if secret is not None else get_settings().session_secret).encode()
    return hmac.new(key, ip.encode(), hashlib.sha256).hexdigest()


def _serializer() -> URLSafeTimedSerializer:
    secret = get_settings().session_secret
    if not secret:
        raise RuntimeError("SESSION_SECRET is not set")
    return URLSafeTimedSerializer(secret, salt="twiggy-session")


def sign_session(user_id: str, now: float | None = None) -> str:
    """Cookie value: signed {user_id, issued_at}. The timestamp is added by itsdangerous."""
    return _serializer().dumps(
        {"uid": user_id, "iat": int(now if now is not None else time.time())}
    )


def verify_session(cookie: str) -> str | None:
    """Return the user id, or None if the cookie is tampered with or expired."""
    max_age = get_settings().session_max_age_hours * 3600
    try:
        data = _serializer().loads(cookie, max_age=max_age)
    except BadSignature:  # also covers SignatureExpired
        return None
    uid = data.get("uid") if isinstance(data, dict) else None
    return uid if isinstance(uid, str) else None

import hashlib

import pytest

from app.core import security
from app.core.config import get_settings
from app.services.tokens import create_token
from tests.helpers import make_user


def test_password_hash_and_verify() -> None:
    h = security.hash_password("s3cret-pass")
    assert h != "s3cret-pass" and h.startswith("$2")
    assert security.verify_password("s3cret-pass", h)
    assert not security.verify_password("wrong", h)


def test_password_uses_cost_12() -> None:
    assert security.hash_password("abcdefgh").startswith("$2b$12$")


def test_too_long_password_rejected() -> None:
    with pytest.raises(ValueError):
        security.hash_password("x" * 73)
    assert not security.verify_password("x" * 73, security.hash_password("x" * 72))


def test_token_format_and_hash() -> None:
    plain, digest, prefix = security.generate_api_token()
    assert plain.startswith("tg_") and len(plain) > 40
    assert digest == hashlib.sha256(plain.encode()).hexdigest() == security.hash_token(plain)
    assert prefix == plain[:10]
    assert security.generate_api_token()[0] != plain


def test_hash_ip_is_stable_keyed_and_not_the_ip() -> None:
    a = security.hash_ip("1.2.3.4", "k1")
    assert a == security.hash_ip("1.2.3.4", "k1")
    assert a != security.hash_ip("1.2.3.4", "k2")
    assert "1.2.3.4" not in a


def test_session_round_trip_and_tamper() -> None:
    cookie = security.sign_session("user-1")
    assert security.verify_session(cookie) == "user-1"
    assert security.verify_session(cookie[:-2] + "xx") is None
    assert security.verify_session("garbage") is None


def test_session_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    cookie = security.sign_session("user-1")
    monkeypatch.setattr(get_settings(), "session_max_age_hours", 0)
    time.sleep(1.1)
    assert security.verify_session(cookie) is None


def test_plain_token_is_never_stored(db) -> None:
    from datetime import UTC, datetime

    user = make_user(db)
    plain, row = create_token(db, user.id, "x", datetime.now(UTC), None)
    db.commit()
    stored = {row.token_hash, row.token_prefix, row.label}
    assert plain not in stored
    assert row.token_hash == hashlib.sha256(plain.encode()).hexdigest()
    assert plain not in row.token_hash

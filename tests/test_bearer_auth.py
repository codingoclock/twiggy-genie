from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from app.models import ApiToken
from app.services.tokens import find_user_for_token, revoke_token
from tests.helpers import make_token, make_user


def _me(client, header: str | None):
    headers = {"Authorization": header} if header is not None else {}
    return client.get("/api/me", headers=headers)


def test_all_failures_look_identical(db_client, db) -> None:
    user = make_user(db)
    revoked = make_token(db, user)
    db.execute(update(ApiToken).values(revoked_at=datetime.now(UTC)))
    expired = make_token(db, user, expires_in=timedelta(seconds=-5))
    cases = [
        None,
        "Bearer",
        "Basic abc",
        "Bearer tg_unknown",
        f"Bearer {revoked}",
        f"Bearer {expired}",
    ]
    responses = [_me(db_client, c) for c in cases]
    assert {r.status_code for r in responses} == {401}
    assert len({r.text for r in responses}) == 1
    assert all(r.headers["www-authenticate"] == "Bearer" for r in responses)


def test_valid_token_works(db_client, db) -> None:
    user = make_user(db)
    r = _me(db_client, f"Bearer {make_token(db, user)}")
    assert r.status_code == 200 and r.json()["email"] == user.email


def test_bad_bearer_does_not_fall_back_to_cookie(db_client) -> None:
    from tests.helpers import signup

    signup(db_client)
    assert db_client.get("/api/me").status_code == 200  # cookie alone works
    assert _me(db_client, "Bearer tg_nope").status_code == 401


def test_last_used_is_throttled(db) -> None:
    user = make_user(db)
    plain = make_token(db, user)
    t0 = datetime.now(UTC)

    def last_used() -> datetime | None:
        db.expire_all()
        return db.query(ApiToken).one().last_used_at

    assert find_user_for_token(db, plain, t0) is not None
    assert last_used() == t0
    find_user_for_token(db, plain, t0 + timedelta(minutes=2))  # within 5 min: no write
    assert last_used() == t0
    find_user_for_token(db, plain, t0 + timedelta(minutes=6))  # older than 5 min: write
    assert last_used() == t0 + timedelta(minutes=6)


def test_revoke_only_own_token(db) -> None:
    a, b = make_user(db, "a@x.com"), make_user(db, "b@x.com")
    make_token(db, b)
    b_token = db.query(ApiToken).one()
    assert revoke_token(db, a.id, b_token.id, datetime.now(UTC)) is False
    db.refresh(b_token)
    assert b_token.revoked_at is None

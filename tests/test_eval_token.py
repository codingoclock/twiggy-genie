from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditEvent, User

BODY = {"diet": "veg", "allergens": ["peanuts"], "city": "Bangalore", "budget": 300}


def _token(client, **overrides):
    return client.post("/api/eval/token", json={**BODY, **overrides})


def test_valid_body_returns_exactly_one_key(db_client) -> None:
    r = _token(db_client)
    assert r.status_code == 200
    assert list(r.json()) == ["token"]
    assert r.json()["token"].startswith("tg_")


def test_two_calls_make_two_different_users(db_client) -> None:
    t1, t2 = _token(db_client).json()["token"], _token(db_client).json()["token"]
    ids = {
        db_client.get("/api/me", headers={"Authorization": f"Bearer {t}"}).json()["id"]
        for t in (t1, t2)
    }
    assert len(ids) == 2


def test_token_works_on_me_with_normalized_profile(db_client) -> None:
    token = _token(db_client).json()["token"]
    me = db_client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["city"] == "Bengaluru"
    assert me["diet"] == "veg"
    assert me["allergens"] == ["peanut"]
    assert me["default_budget"] == 300
    assert me["is_eval_user"] is True
    assert "password_hash" not in me and "token" not in str(me)


def test_diet_and_city_aliases(db_client) -> None:
    token = _token(db_client, diet="Non-Veg", city="Bombay").json()["token"]
    me = db_client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert (me["diet"], me["city"]) == ("nonveg", "Mumbai")


def test_invalid_diet_and_city_are_422(db_client) -> None:
    assert _token(db_client, diet="pescatarian").status_code == 422
    r = _token(db_client, city="Atlantis")
    assert r.status_code == 422 and "Bengaluru" in r.text


def test_extra_fields_ignored_and_budget_optional(db_client) -> None:
    r = db_client.post("/api/eval/token", json={"diet": "jain", "city": "Pune", "extra": 1})
    assert r.status_code == 200


def test_unknown_allergen_kept_and_audited(db_client, db) -> None:
    token = _token(db_client, allergens=["peanuts", "Kryptonite"]).json()["token"]
    me = db_client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["allergens"] == ["peanut", "kryptonite"]
    events = db.scalars(select(AuditEvent).where(AuditEvent.type == "eval_unknown_allergen")).all()
    assert len(events) == 1 and events[0].payload == {"values": ["kryptonite"]}


def test_eval_user_has_no_password_and_no_raw_ip(db_client, db) -> None:
    _token(db_client)
    user = db.scalars(select(User)).one()
    assert user.password_hash is None and user.email.startswith("eval+")
    event = db.scalars(select(AuditEvent).where(AuditEvent.type == "eval_token_issued")).one()
    assert event.ip_hash and "testclient" not in event.ip_hash


def test_rate_limit_returns_429(db_client, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "eval_token_rate_limit_per_min", 3)
    assert [_token(db_client).status_code for _ in range(3)] == [200, 200, 200]
    r = _token(db_client)
    assert r.status_code == 429 and r.headers["retry-after"] == "60"

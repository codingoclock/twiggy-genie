from sqlalchemy import select

from app.models import ApiToken, User
from tests.helpers import SIGNUP_FORM, make_user, signup

BAD_ORIGIN = {"Origin": "https://evil.example"}


def test_signup_sets_cookie_and_profile_loads(db_client, db) -> None:
    r = signup(db_client)
    assert r.status_code == 303 and r.headers["location"] == "/profile"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie
    page = db_client.get("/profile")
    assert page.status_code == 200 and "Asha" in page.text
    user = db.scalars(select(User)).one()
    assert user.email == "asha@example.com" and user.password_hash != SIGNUP_FORM["password"]
    assert user.allergens == ["peanut"] and user.diet == "veg" and user.lat == 12.97


def test_signup_validation_and_duplicate(db_client) -> None:
    assert signup(db_client, password="short").status_code == 400
    assert signup(db_client, email="not-an-email").status_code == 400
    assert signup(db_client, diet="alien").status_code == 400
    assert signup(db_client).status_code == 303
    assert signup(db_client, email="ASHA@example.com").status_code == 400  # same email, any case


def test_login_errors_are_generic(db_client, db) -> None:
    signup(db_client)
    db_client.cookies.clear()
    wrong_pw = db_client.post("/login", data={"email": "asha@example.com", "password": "nope-nope"})
    no_user = db_client.post("/login", data={"email": "ghost@example.com", "password": "nope-nope"})
    eval_user = make_user(db, "eval+1@twiggy.test")  # NULL password_hash
    no_pw = db_client.post("/login", data={"email": eval_user.email, "password": "whatever1"})
    for r in (wrong_pw, no_user, no_pw):
        assert r.status_code == 401 and "Invalid email or password" in r.text
    assert wrong_pw.text.count("error") == no_user.text.count("error")


def test_login_works_and_logout_clears(db_client) -> None:
    signup(db_client)
    db_client.cookies.clear()
    r = db_client.post(
        "/login",
        data={"email": "Asha@Example.com", "password": "correct-horse"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert db_client.get("/profile").status_code == 200
    db_client.post("/logout")
    assert db_client.get("/profile", follow_redirects=False).status_code == 303


def test_unauthenticated_profile_redirects(db_client) -> None:
    r = db_client.get("/profile", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_tampered_cookie_is_logged_out(db_client) -> None:
    signup(db_client)
    good = db_client.cookies.get("twiggy_session")
    db_client.cookies.clear()
    db_client.cookies.set("twiggy_session", good[:-3] + "abc")
    assert db_client.get("/profile", follow_redirects=False).status_code == 303
    assert db_client.get("/api/me").status_code == 401


def test_foreign_or_missing_origin_is_403(db_client) -> None:
    r = db_client.post("/signup", data=SIGNUP_FORM, headers=BAD_ORIGIN)
    assert r.status_code == 403
    assert (
        db_client.post(
            "/login", data={"email": "a@b.co", "password": "x"}, headers=BAD_ORIGIN
        ).status_code
        == 403
    )
    assert db_client.post("/logout", headers=BAD_ORIGIN).status_code == 403
    no_origin = db_client.post(
        "/login", data={"email": "a@b.co", "password": "x"}, headers={"Origin": ""}
    )
    assert no_origin.status_code == 403


def test_profile_update(db_client, db) -> None:
    signup(db_client)
    r = db_client.post(
        "/profile",
        data={
            "name": "Asha K",
            "city": "Mumbai",
            "address_text": "Bandra",
            "diet": "jain",
            "allergens": ["gluten", "dairy"],
            "default_budget": "450",
        },
    )
    assert r.status_code == 200 and "Profile saved" in r.text
    db.expire_all()
    user = db.scalars(select(User)).one()
    assert (user.city, user.diet, user.default_budget) == ("Mumbai", "jain", 450)
    assert user.allergens == ["dairy", "gluten"] and user.lat == 19.06


def test_mcp_token_created_shown_once_and_works(db_client, db) -> None:
    signup(db_client)
    created = db_client.post("/profile/tokens", data={"label": "Claude"})
    plain = next(
        w for w in created.text.replace("<", " ").replace(">", " ").split() if w.startswith("tg_")
    )
    assert "/mcp" in created.text
    again = db_client.get("/profile")
    assert plain not in again.text and plain[:10] in again.text  # only the prefix is listed
    assert db_client.get("/api/me", headers={"Authorization": f"Bearer {plain}"}).status_code == 200
    row = db.scalars(select(ApiToken)).one()
    assert row.expires_at is not None and (row.expires_at - row.created_at).days == 90
    db_client.post(f"/profile/tokens/{row.id}/revoke")
    assert db_client.get("/api/me", headers={"Authorization": f"Bearer {plain}"}).status_code == 401


def test_user_cannot_revoke_another_users_token(db_client, db) -> None:
    from tests.helpers import make_token

    victim = make_user(db, "victim@example.com")
    victim_token = make_token(db, victim)
    token_id = db.scalars(select(ApiToken)).one().id
    signup(db_client)  # logged in as Asha
    assert db_client.post(f"/profile/tokens/{token_id}/revoke").status_code == 404
    assert (
        db_client.get("/api/me", headers={"Authorization": f"Bearer {victim_token}"}).status_code
        == 200
    )


def test_each_token_only_sees_its_own_user(db_client, db) -> None:
    from tests.helpers import make_token

    a, b = make_user(db, "a@x.com"), make_user(db, "b@x.com")
    ta, tb = make_token(db, a), make_token(db, b)
    for token, user in ((ta, a), (tb, b)):
        me = db_client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).json()
        assert me["email"] == user.email

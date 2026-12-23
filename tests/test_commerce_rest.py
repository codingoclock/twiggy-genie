"""REST layer: thin wrappers. These tests check HTTP shape, auth and error JSON."""

from datetime import timedelta

from tests.helpers import make_token, make_user


def auth(db, **user_kw) -> dict[str, str]:
    user = make_user(db, **user_kw)
    return {"Authorization": f"Bearer {make_token(db, user)}"}


def test_requires_auth(db_client) -> None:
    for method, path in [
        ("get", "/api/restaurants"),
        ("get", "/api/cart"),
        ("post", "/api/orders/preview"),
        ("get", "/api/orders"),
        ("delete", "/api/cart"),
    ]:
        r = getattr(db_client, method)(path)
        assert r.status_code == 401, path


def test_search_and_menu(db_client, db) -> None:
    h = auth(db, diet="veg", allergens=["peanut"])
    res = db_client.get("/api/restaurants", params={"cuisine": "south"}, headers=h).json()
    assert [r["id"] for r in res["restaurants"]] == ["R001"]
    assert res["restaurants"][0]["description"]["note"].startswith("Restaurant-provided")
    menu = db_client.get("/api/restaurants/R001/menu", headers=h).json()
    assert "D0002" not in {d["id"] for d in menu["dishes"]}
    assert {"name", "reason"} == set(menu["hidden_for_your_safety"][0])
    assert db_client.get("/api/restaurants/R999/menu", headers=h).status_code == 404


def test_error_json_shape(db_client, db) -> None:
    h = auth(db, allergens=["peanut"])
    r = db_client.post("/api/cart/items", json={"dish_id": "D0002"}, headers=h)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "ALLERGEN_CONFLICT" and "peanut" in err["message"] and "details" in err


def test_validation_error_for_bad_query(db_client, db) -> None:
    h = auth(db)
    assert (
        db_client.get("/api/restaurants", params={"max_price": "abc"}, headers=h).status_code == 422
    )
    assert db_client.get("/api/restaurants", params={"spice_min": 9}, headers=h).status_code == 422


def test_full_order_flow_over_rest(db_client, db, clock) -> None:
    h = auth(db)
    cart = db_client.post("/api/cart/items", json={"dish_id": "D0001", "qty": 2}, headers=h).json()
    assert cart["total"] == 265
    assert db_client.get("/api/cart", headers=h).json()["items"][0]["qty"] == 2
    preview = db_client.post("/api/orders/preview", json={}, headers=h).json()
    placed = db_client.post(
        "/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=h
    )
    assert placed.status_code == 200 and placed.json()["status"] == "PLACED"
    oid = placed.json()["order_id"]
    again = db_client.post(
        "/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=h
    )
    assert again.status_code == 409 and again.json()["error"]["code"] == "CONFIRMATION_USED"
    clock.now += timedelta(seconds=130)
    assert db_client.get(f"/api/orders/{oid}", headers=h).json()["status"] == "OUT_FOR_DELIVERY"
    assert [o["order_id"] for o in db_client.get("/api/orders", headers=h).json()] == [oid]
    clock.now += timedelta(seconds=100)
    assert db_client.post(f"/api/orders/{oid}/cancel", headers=h).status_code == 409


def test_patch_and_delete_cart(db_client, db) -> None:
    h = auth(db)
    db_client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=h)
    assert (
        db_client.patch("/api/cart/items/D0001", json={"qty": 4}, headers=h).json()["subtotal"]
        == 480
    )
    assert db_client.delete("/api/cart", headers=h).json()["items"] == []


def test_another_users_order_is_404_not_403(db_client, db) -> None:
    a, b = auth(db, email="a@x.com"), auth(db, email="b@x.com")
    db_client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=a)
    pid = db_client.post("/api/orders/preview", json={}, headers=a).json()["confirmation_id"]
    oid = db_client.post("/api/orders", json={"confirmation_id": pid}, headers=a).json()["order_id"]
    assert db_client.get(f"/api/orders/{oid}", headers=b).status_code == 404
    assert db_client.post(f"/api/orders/{oid}/cancel", headers=b).status_code == 404
    assert (
        db_client.post("/api/orders", json={"confirmation_id": pid}, headers=b).status_code == 404
    )
    assert db_client.get("/api/orders", headers=b).json() == []


def test_user_id_in_body_is_ignored(db_client, db) -> None:
    a, b = auth(db, email="a@x.com"), auth(db, email="b@x.com")
    db_client.post(
        "/api/cart/items", json={"dish_id": "D0001", "user_id": "someone-else"}, headers=a
    )
    assert db_client.get("/api/cart", headers=b).json()["items"] == []
    assert db_client.get("/api/cart", headers=a).json()["items"]

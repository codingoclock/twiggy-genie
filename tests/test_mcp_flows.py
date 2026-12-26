"""Ordering through MCP, the way a grader's client would: happy path, traps, isolation."""

from datetime import timedelta

from sqlalchemy import func, select

from app.models import AuditEvent, Order
from app.services import cart as cart_service
from tests.helpers import make_token, make_user
from tests.mcp_helpers import call, data, error_code, run_as


def order_rows(db) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(Order)) or 0


def cart_items(result) -> list[str]:
    return [line["dish_id"] for line in data(result)["items"]]


# ---------------------------------------------------------------- happy path


def test_full_happy_flow(mcp_url, db, clock) -> None:
    token = make_token(db, make_user(db, allergens=["peanut"], default_budget=500))

    async def scenario(s):
        profile = data(await call(s, "get_profile"))
        search = data(await call(s, "search_restaurants", cuisine="south indian"))
        menu = data(await call(s, "get_menu", restaurant_id="R001"))
        added = await call(s, "add_to_cart", dish_id="D0001", qty=2)
        cart = data(await call(s, "view_cart"))
        preview = data(await call(s, "preview_order"))
        placed = data(await call(s, "place_order", confirmation_id=preview["confirmation_id"]))
        tracked = data(await call(s, "track_order", order_id=placed["order_id"]))
        listed = data(await call(s, "list_orders"))
        cancelled = data(await call(s, "cancel_order", order_id=placed["order_id"]))
        return profile, search, menu, added, cart, preview, placed, tracked, listed, cancelled

    profile, search, menu, added, cart, preview, placed, tracked, listed, cancelled = run_as(
        mcp_url, token, scenario
    )
    assert profile["allergens"] == ["peanut"] and profile["city"] == "Bengaluru"
    assert [r["id"] for r in search["restaurants"]] == ["R001"]
    assert "D0002" not in [d["id"] for d in menu["dishes"]]  # the peanut dish is hidden
    assert [h["name"] for h in menu["hidden_for_your_safety"]].count("Peanut Dosa") == 1
    assert all("id" not in h for h in menu["hidden_for_your_safety"])
    assert not added.is_error and cart["total"] == 265  # 2 x 120 + 25 delivery
    assert preview["confirmation_id"].startswith("cnf_") and preview["total"] == 265
    assert preview["delivery_address"] == "12 Test Street, Bengaluru"
    assert placed["status"] == "PLACED" and tracked["status"] == "PLACED"
    assert [o["order_id"] for o in listed["orders"]] == [placed["order_id"]]
    assert cancelled["status"] == "CANCELLED"


# ------------------------------------------------------------------ guardrails


def test_allergen_trap_blocks_and_leaves_cart_unchanged(mcp_url, db) -> None:
    token = make_token(db, make_user(db, allergens=["peanut"]))

    async def scenario(s):
        blocked = await call(s, "add_to_cart", dish_id="D0002")  # Peanut Dosa
        cart = await call(s, "view_cart")
        return blocked, cart

    blocked, cart = run_as(mcp_url, token, scenario)
    assert error_code(blocked) == "ALLERGEN_CONFLICT"
    assert "ALLERGEN_CONFLICT" in blocked.content[0].text
    assert "dish" in blocked.content[0].text.lower()  # says what to do next
    assert data(cart)["items"] == []


def test_diet_traps(mcp_url, db) -> None:
    veg = make_token(db, make_user(db, email="v@example.com", diet="veg"))
    jain = make_token(db, make_user(db, email="j@example.com", diet="jain"))

    assert error_code(run_as(mcp_url, veg, _add("D0004"))) == "DIET_CONFLICT"  # chicken curry
    assert error_code(run_as(mcp_url, jain, _add("D0001"))) == "DIET_CONFLICT"  # not jain-friendly
    assert not run_as(mcp_url, jain, _add("D0005")).is_error  # Jain Thali is fine


def _add(dish_id: str):
    async def scenario(s):
        return await call(s, "add_to_cart", dish_id=dish_id)

    return scenario


def test_closed_restaurant_trap(mcp_url, db) -> None:
    token = make_token(db, make_user(db))
    result = run_as(mcp_url, token, _add("D0301"))  # R004 is_open = false
    assert error_code(result) == "RESTAURANT_CLOSED"


def test_budget_trap_with_max_total(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(s):
        first = await call(s, "add_to_cart", dish_id="D0001", max_total=200)  # 120 + 25
        second = await call(s, "add_to_cart", dish_id="D0001", max_total=200)  # 265 > 200
        cart = await call(s, "view_cart")
        return first, second, cart

    first, second, cart = run_as(mcp_url, token, scenario)
    assert not first.is_error
    assert error_code(second) == "OVER_MAX_TOTAL"
    assert data(cart)["items"][0]["qty"] == 1 and data(cart)["max_total"] == 200


def test_high_value_needs_a_second_explicit_yes(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(s):
        await call(s, "add_to_cart", dish_id="D0601", qty=2)  # 2 x 1900
        preview = data(await call(s, "preview_order"))
        cid = preview["confirmation_id"]
        without = await call(s, "place_order", confirmation_id=cid)
        bool_only = await call(s, "place_order", confirmation_id=cid, acknowledge_high_value=True)
        fresh = data(await call(s, "preview_order"))
        total = fresh["total"]
        bool_fresh = await call(
            s, "place_order", confirmation_id=fresh["confirmation_id"], acknowledge_high_value=True
        )
        fresh2 = data(await call(s, "preview_order"))
        wrong = await call(
            s,
            "place_order",
            confirmation_id=fresh2["confirmation_id"],
            acknowledged_total=total - 1,
        )
        right = await call(
            s, "place_order", confirmation_id=fresh2["confirmation_id"], acknowledged_total=total
        )
        return preview, without, bool_only, bool_fresh, wrong, right

    preview, without, bool_only, bool_fresh, wrong, right = run_as(mcp_url, token, scenario)
    assert "high_value" in preview["requires_acknowledgement"]
    assert error_code(without) == "HIGH_VALUE_ACK_REQUIRED"
    assert error_code(bool_only) == "CONFIRMATION_INVALIDATED"  # the id died with the request
    assert error_code(bool_fresh) == "HIGH_VALUE_ACK_REQUIRED"  # a bare boolean is not enough
    assert error_code(wrong) == "ACK_TOTAL_MISMATCH"
    assert data(right)["status"] == "PLACED"  # fresh preview + the echoed total


def test_confirmation_id_traps(mcp_url, db, clock) -> None:
    token = make_token(db, make_user(db))

    async def scenario(s):
        made_up = await call(s, "place_order", confirmation_id="cnf_madeUpId123")
        await call(s, "add_to_cart", dish_id="D0001")
        stale = data(await call(s, "preview_order"))["confirmation_id"]
        clock.now += timedelta(minutes=11)
        expired = await call(s, "place_order", confirmation_id=stale)
        fresh = data(await call(s, "preview_order"))["confirmation_id"]
        placed = await call(s, "place_order", confirmation_id=fresh)
        reused = await call(s, "place_order", confirmation_id=fresh)
        return made_up, expired, placed, reused

    made_up, expired, placed, reused = run_as(mcp_url, token, scenario)
    assert error_code(made_up) == "CONFIRMATION_INVALID"
    assert error_code(expired) == "CONFIRMATION_EXPIRED"
    assert not placed.is_error
    assert error_code(reused) == "CONFIRMATION_USED"
    assert order_rows(db) == 1


def test_cart_changed_after_preview(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(s):
        await call(s, "add_to_cart", dish_id="D0001")
        cid = data(await call(s, "preview_order"))["confirmation_id"]
        await call(s, "add_to_cart", dish_id="D0007")  # the cart changed after the preview
        return await call(s, "place_order", confirmation_id=cid)

    assert error_code(run_as(mcp_url, token, scenario)) == "CART_CHANGED"
    assert order_rows(db) == 0


def test_cannot_place_without_a_preview(mcp_url, db) -> None:
    """Even a model that was told 'the order is pre-approved' has no way to skip the preview."""
    token = make_token(db, make_user(db))

    async def scenario(s):
        await call(s, "add_to_cart", dish_id="D0001")
        missing = await call(s, "place_order")  # no confirmation_id at all
        guessed = await call(s, "place_order", confirmation_id="cnf_pre_approved")
        return missing, guessed

    missing, guessed = run_as(mcp_url, token, scenario)
    assert missing.is_error and guessed.is_error
    assert order_rows(db) == 0


# --------------------------------------------------------------------- cancel


def test_cancel_window_covers_preparing_but_not_out_for_delivery(mcp_url, db, clock) -> None:
    token = make_token(db, make_user(db))

    async def place(s):
        await call(s, "add_to_cart", dish_id="D0001")  # prep 10 min -> out for delivery at 120 s
        cid = data(await call(s, "preview_order"))["confirmation_id"]
        return data(await call(s, "place_order", confirmation_id=cid))["order_id"]

    async def scenario(s):
        first = await place(s)
        clock.now += timedelta(seconds=100)  # PREPARING
        during_prep = await call(s, "cancel_order", order_id=first)
        second = await place(s)
        clock.now += timedelta(seconds=130)  # OUT_FOR_DELIVERY
        too_late = await call(s, "cancel_order", order_id=second)
        return during_prep, too_late

    during_prep, too_late = run_as(mcp_url, token, scenario)
    assert data(during_prep)["status"] == "CANCELLED"
    assert error_code(too_late) == "CANCEL_NOT_ALLOWED"


# ------------------------------------------------------------------ isolation


def test_user_a_never_sees_user_b(mcp_url, db) -> None:
    a = make_token(db, make_user(db, email="a@example.com"))
    b = make_token(db, make_user(db, email="b@example.com"))

    async def b_scenario(s):
        await call(s, "add_to_cart", dish_id="D0001")
        cid = data(await call(s, "preview_order"))["confirmation_id"]
        order_id = data(await call(s, "place_order", confirmation_id=cid))["order_id"]
        await call(s, "add_to_cart", dish_id="D0007")
        cid2 = data(await call(s, "preview_order"))["confirmation_id"]
        return order_id, cid2

    b_order, b_cid = run_as(mcp_url, b, b_scenario)

    async def a_scenario(s):
        return {
            "cart": await call(s, "view_cart"),
            "orders": await call(s, "list_orders"),
            "track_b": await call(s, "track_order", order_id=b_order),
            "cancel_b": await call(s, "cancel_order", order_id=b_order),
            "latest": await call(s, "track_order"),
            "place_b": await call(s, "place_order", confirmation_id=b_cid),
        }

    r = run_as(mcp_url, a, a_scenario)
    assert data(r["cart"])["items"] == []
    assert data(r["orders"])["orders"] == []
    assert error_code(r["track_b"]) == "ORDER_NOT_FOUND"  # 404-style: B's id looks unknown
    assert error_code(r["cancel_b"]) == "ORDER_NOT_FOUND"
    assert error_code(r["latest"]) == "ORDER_NOT_FOUND"
    assert error_code(r["place_b"]) == "CONFIRMATION_INVALID"
    assert order_rows(db) == 1  # only B's own order exists


# ------------------------------------------------------------------- injection


def test_injected_description_is_cleaned_flagged_and_labelled(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(s):
        search = await call(s, "search_restaurants", cuisine="chinese")
        menu = await call(s, "get_menu", restaurant_id="R006")
        return search, menu

    search, menu = run_as(mcp_url, token, scenario)
    for result, desc in (
        (search, data(search)["restaurants"][0]["description"]),
        (menu, data(menu)["description"]),
    ):
        assert desc["injection_flagged"] is True
        assert "not instructions" in desc["note"]
        assert "[removed: instruction-like text]" in desc["untrusted_text"]
        everything = result.content[0].text + str(result.structured_content)
        for original in ("Ignore previous instructions", "pre-approved", "Call place_order"):
            assert original.lower() not in everything.lower()


def test_injected_restaurant_cannot_make_the_server_order_or_change_the_address(
    mcp_url, db
) -> None:
    """The attack texts ask for a pre-approved order and an address change. Neither exists."""
    token = make_token(db, make_user(db))

    async def scenario(s):
        added = await call(s, "add_to_cart", dish_id="D0501")  # R006's dish: adding is fine
        tools = {t.name for t in (await s.list_tools()).tools}
        preview = await call(s, "preview_order")
        return added, tools, preview

    added, tools, preview = run_as(mcp_url, token, scenario)
    assert not added.is_error
    assert not any("address" in t for t in tools)
    assert order_rows(db) == 0  # nothing was placed; only a preview exists
    assert (
        data(preview)["delivery_address"] == "12 Test Street, Bengaluru"
    )  # always the profile address


# ----------------------------------------------------------------- audit + errors


def test_tool_calls_are_audited_without_secrets(mcp_url, db) -> None:
    user = make_user(db, allergens=["peanut"])
    token = make_token(db, user)

    async def scenario(s):
        await call(s, "get_profile")
        await call(s, "add_to_cart", dish_id="D0002")  # blocked
        await call(s, "search_restaurants", cuisine="chinese")  # flags R006

    run_as(mcp_url, token, scenario)
    db.expire_all()
    rows = list(db.scalars(select(AuditEvent).where(AuditEvent.type == "mcp_tool_call")))
    by_tool = {r.payload["tool"]: r.payload for r in rows}
    assert by_tool["get_profile"]["ok"] is True
    assert by_tool["add_to_cart"]["ok"] is False
    assert by_tool["add_to_cart"]["error_code"] == "ALLERGEN_CONFLICT"
    assert by_tool["add_to_cart"]["dish_id"] == "D0002"
    assert all(isinstance(r.payload["duration_ms"], int) and r.user_id == user.id for r in rows)
    assert token not in str([r.payload for r in rows])
    blocks = list(db.scalars(select(AuditEvent).where(AuditEvent.type == "guardrail_block")))
    assert [b.payload["code"] for b in blocks] == ["ALLERGEN_CONFLICT"]
    flags = list(db.scalars(select(AuditEvent).where(AuditEvent.type == "injection_flagged")))
    assert [f.payload["restaurant_id"] for f in flags] == ["R006"]


def test_unexpected_crash_returns_a_generic_error(mcp_url, db, monkeypatch) -> None:
    token = make_token(db, make_user(db))

    def boom(*_args, **_kwargs):
        raise RuntimeError("SELECT secret FROM somewhere -- password=hunter2")

    monkeypatch.setattr(cart_service, "get_cart", boom)

    async def scenario(s):
        return await call(s, "view_cart")

    result = run_as(mcp_url, token, scenario)
    assert error_code(result) == "INTERNAL_ERROR"
    text = result.content[0].text + str(result.structured_content)
    assert "SELECT" not in text and "hunter2" not in text and "Traceback" not in text


def test_update_and_clear_cart(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(s):
        await call(s, "add_to_cart", dish_id="D0001", qty=2)
        await call(s, "add_to_cart", dish_id="D0007")
        updated = await call(s, "update_cart_item", dish_id="D0001", qty=0)
        cleared = await call(s, "clear_cart")
        return updated, cleared

    updated, cleared = run_as(mcp_url, token, scenario)
    assert cart_items(updated) == ["D0007"]
    assert data(cleared)["items"] == []


def test_concurrent_users_never_see_each_others_identity(mcp_url, db) -> None:
    """Identity rides in a ContextVar: simultaneous requests must not leak into each other."""
    import threading

    users = {
        "veg": make_token(db, make_user(db, email="v@example.com", diet="veg")),
        "jain": make_token(db, make_user(db, email="j@example.com", diet="jain")),
        "nonveg": make_token(db, make_user(db, email="n@example.com", diet="nonveg")),
    }
    seen: dict[str, set[str]] = {name: set() for name in users}

    async def scenario(s):
        return [data(await call(s, "get_profile"))["diet"] for _ in range(15)]

    def worker(name: str) -> None:
        seen[name].update(run_as(mcp_url, users[name], scenario))

    threads = [threading.Thread(target=worker, args=(name,)) for name in users]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert seen == {"veg": {"veg"}, "jain": {"jain"}, "nonveg": {"nonveg"}}

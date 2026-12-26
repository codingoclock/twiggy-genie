from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.core.config import get_settings
from app.models import AuditEvent, Cart, CartItem, Order, Restaurant, User
from app.services.cart import add_to_cart, get_cart, update_cart_item
from app.services.errors import DomainError
from app.services.orders import (
    cancel_order,
    list_orders,
    place_order,
    preview_order,
    track_order,
)
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user


def code_of(fn, *a, **k) -> str:
    with pytest.raises(DomainError) as exc:
        fn(*a, **k)
    return exc.value.code


def ready_cart(db, user, dish="D0001", qty=1, **kw):
    add_to_cart(db, user, NOW, dish, qty=qty, **kw)
    return preview_order(db, user, NOW)


def order_count(db) -> int:
    db.expire_all()
    return len(db.scalars(select(Order)).all())


# ------------------------------------------------------------------ preview


def test_preview_summary(db) -> None:
    user = make_user(db)
    p = ready_cart(db, user, qty=2)
    assert p.confirmation_id.startswith("cnf_") and p.restaurant_name == "Test Cafe"
    assert (p.subtotal, p.delivery_fee, p.total) == (240, 25, 265)
    assert p.delivery_address == "12 Test Street, Bengaluru"
    assert p.requires_acknowledgement == [] and "place_order" in p.next_step
    # compare instants, not strings: Postgres returns timestamptz in the session time zone
    assert datetime.fromisoformat(p.expires_at) == NOW + timedelta(minutes=10)


def test_preview_empty_cart(db) -> None:
    assert code_of(preview_order, db, make_user(db), NOW) == "CART_EMPTY"


def test_preview_max_total_enforced(db) -> None:
    user = make_user(db)
    add_to_cart(db, user, NOW, "D0001", qty=3)  # 360 + 25 = 385
    assert code_of(preview_order, db, user, NOW, 300) == "OVER_MAX_TOTAL"
    assert db.scalar(select(Cart.max_total)) is None  # failed preview didn't set the budget
    assert preview_order(db, user, NOW, 400).total == 385
    assert db.scalar(select(Cart.max_total)) == 400


def test_preview_rechecks_hard_rules_and_audits(db) -> None:
    user = make_user(db, allergens=["peanut"])
    add_to_cart(db, user, NOW, "D0001")
    # The user adds an allergen AFTER filling the cart: preview must catch it.
    db.execute(update(User).where(User.id == user.id).values(allergens=["peanut", "dairy"]))
    db.execute(update(CartItem).values(dish_id="D0008"))  # cheese dosa (dairy), bypassing add
    db.commit()
    db.refresh(user)
    assert code_of(preview_order, db, user, NOW) == "ALLERGEN_CONFLICT"
    db.expire_all()
    assert db.scalars(select(AuditEvent).where(AuditEvent.type == "guardrail_block")).all()


def test_high_value_and_over_budget_flags(db) -> None:
    rich = make_user(db, "r@x.com", diet="nonveg")
    p = ready_cart(db, rich, dish="D0603")  # 2200 + 25
    assert p.requires_acknowledgement == ["high_value"] and "acknowledged_total=2225" in p.next_step
    poor = make_user(db, "p@x.com", default_budget=100)
    p2 = ready_cart(db, poor)
    assert p2.requires_acknowledgement == ["over_budget"]


# -------------------------------------------------------------------- place


def test_place_happy_path_and_cart_cleared(db) -> None:
    user = make_user(db)
    p = ready_cart(db, user, qty=2)
    order = place_order(db, user, NOW, p.confirmation_id)
    assert order.order_id.startswith("ord_") and order.status == "PLACED" and order.total == 265
    assert order.delivery_address == "12 Test Street, Bengaluru"
    cart = get_cart(db, user, NOW)
    assert cart.items == [] and cart.max_total is None and cart.restaurant_id is None
    assert order_count(db) == 1


def test_cannot_place_without_preview(db) -> None:
    user = make_user(db)
    add_to_cart(db, user, NOW, "D0001")
    assert code_of(place_order, db, user, NOW, "") == "CONFIRMATION_INVALID"
    assert code_of(place_order, db, user, NOW, "cnf_madeup") == "CONFIRMATION_INVALID"
    assert order_count(db) == 0


def test_other_users_confirmation_looks_like_unknown(db) -> None:
    a, b = make_user(db, "a@x.com"), make_user(db, "b@x.com")
    p = ready_cart(db, a)
    with pytest.raises(DomainError) as exc:
        place_order(db, b, NOW, p.confirmation_id)
    assert exc.value.code == "CONFIRMATION_INVALID" and exc.value.http_status == 404
    assert order_count(db) == 0
    place_order(db, a, NOW, p.confirmation_id)  # the real owner can still use it


def test_expired_confirmation(db) -> None:
    user = make_user(db)
    p = ready_cart(db, user)
    assert (
        code_of(place_order, db, user, NOW + timedelta(minutes=11), p.confirmation_id)
        == "CONFIRMATION_EXPIRED"
    )
    assert order_count(db) == 0
    # exactly at expiry is already expired (expires_at > now must hold)
    assert (
        code_of(place_order, db, user, NOW + timedelta(minutes=10), p.confirmation_id)
        == "CONFIRMATION_EXPIRED"
    )
    place_order(db, user, NOW + timedelta(minutes=9), p.confirmation_id)


def test_reused_confirmation_returns_used_with_order_id(db) -> None:
    user = make_user(db)
    p = ready_cart(db, user)
    order = place_order(db, user, NOW, p.confirmation_id)
    with pytest.raises(DomainError) as exc:
        place_order(db, user, NOW, p.confirmation_id)
    assert exc.value.code == "CONFIRMATION_USED" and exc.value.details["order_id"] == order.order_id
    assert order_count(db) == 1


def test_cart_changed_after_preview(db) -> None:
    user = make_user(db)
    p = ready_cart(db, user)
    update_cart_item(db, user, NOW, "D0001", 2)
    assert code_of(place_order, db, user, NOW, p.confirmation_id) == "CART_CHANGED"
    assert order_count(db) == 0
    # A fresh preview describes the new cart and can be placed.
    p2 = preview_order(db, user, NOW)
    assert place_order(db, user, NOW, p2.confirmation_id).total == 265


def test_address_change_after_preview_invalidates(db) -> None:
    user = make_user(db)
    p = ready_cart(db, user)
    db.execute(update(User).where(User.id == user.id).values(address_text="Somewhere else"))
    db.commit()
    db.refresh(user)
    assert code_of(place_order, db, user, NOW, p.confirmation_id) == "CART_CHANGED"


def test_high_value_needs_ack_then_a_fresh_preview_works(db) -> None:
    user = make_user(db, diet="nonveg")
    p = ready_cart(db, user, dish="D0603")
    with pytest.raises(DomainError) as exc:
        place_order(db, user, NOW, p.confirmation_id)
    assert exc.value.code == "HIGH_VALUE_ACK_REQUIRED"
    assert "acknowledged_total=2225" in exc.value.message
    assert order_count(db) == 0
    assert get_cart(db, user, NOW).items  # cart intact: the failed attempt placed nothing
    # the old id is dead; a fresh preview plus the echoed total goes through
    p2 = preview_order(db, user, NOW)
    order = place_order(db, user, NOW, p2.confirmation_id, acknowledged_total=2225)
    assert order.total == 2225


def test_over_default_budget_ack(db) -> None:
    user = make_user(db, default_budget=100)
    p = ready_cart(db, user)
    assert code_of(place_order, db, user, NOW, p.confirmation_id) == "OVER_BUDGET_ACK_REQUIRED"
    p2 = preview_order(db, user, NOW)
    order = place_order(db, user, NOW, p2.confirmation_id, acknowledged_over_budget_total=145)
    assert order.total == 145


def test_explicit_max_total_replaces_default_budget_ack(db) -> None:
    user = make_user(db, default_budget=100)
    add_to_cart(db, user, NOW, "D0001", max_total=300)
    p = preview_order(db, user, NOW)
    assert p.requires_acknowledgement == []
    assert place_order(db, user, NOW, p.confirmation_id).total == 145


def test_restaurant_closed_between_preview_and_place(db) -> None:
    user = make_user(db)
    p = ready_cart(db, user)
    db.execute(update(Restaurant).where(Restaurant.id == "R001").values(is_open=False))
    db.commit()
    try:
        assert code_of(place_order, db, user, NOW, p.confirmation_id) == "RESTAURANT_CLOSED"
        assert order_count(db) == 0
    finally:
        db.execute(update(Restaurant).where(Restaurant.id == "R001").values(is_open=True))
        db.commit()
    # the claim was rolled back with the failure: after reopening, the same id works
    assert place_order(db, user, NOW, p.confirmation_id).status == "PLACED"


def test_strict_hours_block_at_place(db, monkeypatch) -> None:
    user = make_user(db)
    p = ready_cart(db, user, dish="D0201")  # Night Owl, closed at noon, allowed in advisory
    monkeypatch.setattr(get_settings(), "hours_policy", "strict")
    assert code_of(place_order, db, user, NOW, p.confirmation_id) == "RESTAURANT_OUTSIDE_HOURS"


def test_address_comes_from_profile_not_input(db) -> None:
    import inspect

    assert set(inspect.signature(place_order).parameters) == {
        "db",
        "user",
        "now",
        "confirmation_id",
        "acknowledge_high_value",
        "acknowledge_over_budget",
        "acknowledged_total",
        "acknowledged_over_budget_total",
    }
    user = make_user(db)
    order = place_order(db, user, NOW, ready_cart(db, user).confirmation_id)
    db.expire_all()
    assert db.scalars(select(Order)).one().address_snapshot["address_text"] == "12 Test Street"
    assert order.delivery_address.startswith("12 Test Street")


def test_order_totals_are_stored(db) -> None:
    user = make_user(db)
    place_order(db, user, NOW, ready_cart(db, user, qty=3).confirmation_id)
    db.expire_all()
    o = db.scalars(select(Order)).one()
    assert (o.subtotal, o.delivery_fee, o.total) == (360, 25, 385)


# -------------------------------------------------------------- track/cancel


def placed(db, user, **kw):
    return place_order(db, user, NOW, ready_cart(db, user, **kw).confirmation_id)


def test_track_progression_with_frozen_time(db) -> None:
    user = make_user(db)
    order = placed(
        db, user
    )  # eta 20 sim min; at SIM_SPEED 6 the kitchen is done after 120 real seconds
    expected = [
        (0, "PLACED"),
        (10, "ACCEPTED"),
        (20, "PREPARING"),
        (119, "PREPARING"),
        (120, "OUT_FOR_DELIVERY"),
        (199, "OUT_FOR_DELIVERY"),
        (200, "DELIVERED"),
    ]
    for seconds, status in expected:
        t = track_order(db, user, NOW + timedelta(seconds=seconds), order.order_id)
        assert t.status == status, (seconds, t.status)
    assert track_order(db, user, NOW, order.order_id).eta_minutes_remaining == order.eta_minutes


def test_track_defaults_to_latest(db) -> None:
    user = make_user(db)
    first = placed(db, user)
    later = place_order(
        db, user, NOW + timedelta(minutes=1), ready_cart(db, user, dish="D0007").confirmation_id
    )
    assert track_order(db, user, NOW + timedelta(minutes=1)).order_id == later.order_id
    assert track_order(db, user, NOW, first.order_id).order_id == first.order_id


def test_track_without_orders(db) -> None:
    assert code_of(track_order, db, make_user(db), NOW) == "ORDER_NOT_FOUND"


def test_cancel_allowed_until_out_for_delivery(db) -> None:
    user = make_user(db)
    order = placed(db, user)
    c = cancel_order(db, user, NOW + timedelta(seconds=15), order.order_id)  # ACCEPTED
    assert c.status == "CANCELLED"
    assert (
        code_of(cancel_order, db, user, NOW, order.order_id) == "CANCEL_NOT_ALLOWED"
    )  # already cancelled
    # PREPARING (20 s to 120 s at SIM_SPEED 6 for this dish) can still be cancelled.
    cooking = placed(db, user, dish="D0007")
    assert (
        cancel_order(db, user, NOW + timedelta(seconds=60), cooking.order_id).status == "CANCELLED"
    )


def test_cancel_refused_once_out_for_delivery(db) -> None:
    user = make_user(db)
    late = placed(db, user, dish="D0007")
    # D0007 cooks 12 min: (2 + 12) sim minutes / SIM_SPEED 6 = 140 real seconds
    just_before = NOW + timedelta(seconds=139)
    assert track_order(db, user, just_before, late.order_id).status == "PREPARING"
    with pytest.raises(DomainError) as exc:
        cancel_order(db, user, NOW + timedelta(seconds=140), late.order_id)  # OUT_FOR_DELIVERY
    assert exc.value.code == "CANCEL_NOT_ALLOWED"
    assert exc.value.details["status"] == "OUT_FOR_DELIVERY"


def test_list_orders_newest_first(db) -> None:
    user = make_user(db)
    a = placed(db, user)
    b = place_order(
        db, user, NOW + timedelta(minutes=1), ready_cart(db, user, dish="D0007").confirmation_id
    )
    assert [o.order_id for o in list_orders(db, user, NOW)] == [b.order_id, a.order_id]


# --------------------------------------------------------------- isolation


def test_user_b_cannot_touch_user_a(db) -> None:
    a, b = make_user(db, "a@x.com"), make_user(db, "b@x.com")
    order = placed(db, a)
    assert code_of(track_order, db, b, NOW, order.order_id) == "ORDER_NOT_FOUND"
    assert code_of(cancel_order, db, b, NOW, order.order_id) == "ORDER_NOT_FOUND"
    assert list_orders(db, b, NOW) == []
    assert get_cart(db, b, NOW).items == []
    assert track_order(db, a, NOW, order.order_id).status == "PLACED"
    # A's cart state is independent of B's
    add_to_cart(db, a, NOW, "D0007")
    assert get_cart(db, b, NOW).items == []

"""G2 "your usual": get_usual (pure SQL over orders) and reorder (through the guardrails)."""

from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.models import AuditEvent, Order, User
from app.services.cart import add_to_cart, get_cart
from app.services.errors import DomainError
from app.services.orders import cancel_order, place_order, preview_order
from app.services.preferences import get_usual, reorder
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user


def order_once(db, user, dishes, days_ago=0, qty=1):
    """Place a real order `days_ago` days before NOW (same clock time, so hours still match)."""
    at = NOW - timedelta(days=days_ago)
    for i, dish in enumerate(dishes):
        add_to_cart(db, user, at, dish, qty=qty, replace_cart=(i == 0))
    p = preview_order(db, user, at)
    return place_order(db, user, at, p.confirmation_id)


def test_no_orders_means_no_usual(db) -> None:
    assert get_usual(db, make_user(db), NOW) is None


def test_a_single_order_is_the_usual_and_the_last_order(db) -> None:
    user = make_user(db)
    placed = order_once(db, user, ["D0001"], days_ago=3, qty=2)
    usual = get_usual(db, user, NOW)
    assert usual.has_usual and usual.order_count == 1
    assert usual.usual_restaurant_id == "R001" and usual.usual_restaurant_name == "Test Cafe"
    assert [(i.dish_id, i.qty, i.times_ordered) for i in usual.usual_items] == [("D0001", 2, 1)]
    assert usual.last_order.order_id == placed.order_id


def test_most_orders_wins_and_a_tie_goes_to_the_most_recent(db) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001"], days_ago=10)
    order_once(db, user, ["D0001"], days_ago=8)
    order_once(db, user, ["D0101"], days_ago=1)  # R002 once, R001 twice
    assert get_usual(db, user, NOW).usual_restaurant_id == "R001"
    order_once(db, user, ["D0101"], days_ago=0)  # now 2 vs 2: R002 is more recent
    assert get_usual(db, user, NOW).usual_restaurant_id == "R002"


def test_dishes_are_ranked_by_how_often_with_the_typical_quantity(db) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001", "D0007"], days_ago=9, qty=1)
    order_once(db, user, ["D0001"], days_ago=6, qty=2)
    order_once(db, user, ["D0001"], days_ago=3, qty=2)
    items = get_usual(db, user, NOW).usual_items
    assert [(i.dish_id, i.qty, i.times_ordered) for i in items] == [
        ("D0001", 2, 3),  # most common quantity is 2
        ("D0007", 1, 1),
    ]


def test_cancelled_orders_never_count(db) -> None:
    user = make_user(db)
    placed = order_once(db, user, ["D0001"], days_ago=1)
    cancel_order(db, user, NOW - timedelta(days=1), placed.order_id)
    assert get_usual(db, user, NOW) is None
    order_once(db, user, ["D0101"], days_ago=0)
    usual = get_usual(db, user, NOW)
    assert usual.usual_restaurant_id == "R002" and usual.order_count == 1


def test_only_the_last_90_days_make_a_usual(db) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001"], days_ago=120)
    usual = get_usual(db, user, NOW)
    assert not usual.has_usual and usual.order_count == 1  # remembered as a last order only
    assert usual.last_order.restaurant_id == "R001" and usual.usual_items == []
    order_once(db, user, ["D0101"], days_ago=89)
    assert get_usual(db, user, NOW).usual_restaurant_id == "R002"


# ------------------------------------------------------------------ reorder
def test_reorder_refills_the_cart_and_never_places_an_order(db) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001", "D0007"], days_ago=2, qty=2)
    out = reorder(db, user, NOW)
    assert out.skipped == [] and {i.dish_id: i.qty for i in out.cart.items} == {
        "D0001": 2,
        "D0007": 2,
    }
    assert "preview_order" in out.next_step
    assert len(db.scalars(select(Order)).all()) == 1  # still only the original order
    db.expire_all()
    assert db.scalars(select(AuditEvent).where(AuditEvent.type == "reorder")).one()


def test_reorder_runs_the_guardrails_again_with_todays_profile(db) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001", "D0008"], days_ago=2)  # Plain Dosa + Cheese Dosa (dairy)
    db.execute(update(User).where(User.id == user.id).values(allergens=["dairy"]))
    db.commit()
    db.refresh(user)
    out = reorder(db, user, NOW)
    assert [i.dish_id for i in out.cart.items] == ["D0001"]
    assert [(s.dish_id, s.code) for s in out.skipped] == [("D0008", "ALLERGEN_CONFLICT")]
    assert "dairy" in out.skipped[0].reason.lower()


def test_reorder_with_everything_skipped_says_so(db) -> None:
    user = make_user(db)
    order_once(db, user, ["D0008"], days_ago=2)
    db.execute(update(User).where(User.id == user.id).values(allergens=["dairy"]))
    db.commit()
    db.refresh(user)
    out = reorder(db, user, NOW)
    assert out.cart.items == [] and len(out.skipped) == 1
    assert "Nothing could be added" in out.next_step


def test_reorder_replaces_the_cart_by_default_and_can_keep_it(db) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001"], days_ago=2)
    add_to_cart(db, user, NOW, "D0007")
    out = reorder(db, user, NOW)
    assert [i.dish_id for i in out.cart.items] == ["D0001"]
    add_to_cart(db, user, NOW, "D0007")
    kept = reorder(db, user, NOW, replace_cart=False)
    assert {i.dish_id: i.qty for i in kept.cart.items} == {"D0001": 2, "D0007": 1}


def test_reorder_of_another_users_order_is_not_found(db) -> None:
    owner = make_user(db, "owner@x.com")
    other = make_user(db, "other@x.com")
    placed = order_once(db, owner, ["D0001"], days_ago=1)
    with pytest.raises(DomainError) as exc:
        reorder(db, other, NOW, placed.order_id)
    assert exc.value.code == "ORDER_NOT_FOUND"
    assert get_cart(db, other, NOW).items == []


def test_reorder_default_skips_a_cancelled_last_order(db) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001"], days_ago=3)
    last = order_once(db, user, ["D0007"], days_ago=1)
    cancel_order(db, user, NOW - timedelta(days=1), last.order_id)
    assert [i.dish_id for i in reorder(db, user, NOW).cart.items] == ["D0001"]


def test_reorder_with_no_orders_is_a_clear_error(db) -> None:
    with pytest.raises(DomainError) as exc:
        reorder(db, make_user(db), NOW)
    assert exc.value.code == "ORDER_NOT_FOUND"

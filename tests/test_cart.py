import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditEvent, Cart, CartItem
from app.services.cart import add_to_cart, clear_cart, get_cart, update_cart_item
from app.services.errors import DomainError
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user


def code_of(fn, *a, **k) -> str:
    with pytest.raises(DomainError) as exc:
        fn(*a, **k)
    return exc.value.code


def audit_codes(db) -> list[str]:
    db.expire_all()
    return [
        e.payload["code"]
        for e in db.scalars(select(AuditEvent).where(AuditEvent.type == "guardrail_block"))
    ]


def line_count(db) -> int:
    db.expire_all()
    return len(db.scalars(select(CartItem)).all())


def test_empty_cart(db) -> None:
    view = get_cart(db, make_user(db), NOW)
    assert view.items == [] and view.total == 0 and not view.is_orderable


def test_add_happy_path_prices_and_fee(db) -> None:
    user = make_user(db)
    view = add_to_cart(db, user, NOW, "D0001", qty=2)
    assert view.restaurant_id == "R001" and view.subtotal == 240
    assert view.delivery_fee == 25 and view.total == 265 and view.is_orderable
    assert view.items[0].qty == 2 and view.items[0].unit_price == 120
    assert view.eta_minutes == 10 + 10  # prep 10 + ride (~10 min)


def test_allergen_conflict_blocks_leaves_cart_unchanged_and_audits(db) -> None:
    user = make_user(db, allergens=["peanut"])
    assert code_of(add_to_cart, db, user, NOW, "D0002") == "ALLERGEN_CONFLICT"
    assert line_count(db) == 0
    assert audit_codes(db) == ["ALLERGEN_CONFLICT"]


def test_diet_conflict_blocks(db) -> None:
    user = make_user(db, diet="veg")
    assert code_of(add_to_cart, db, user, NOW, "D0004") == "DIET_CONFLICT"
    assert audit_codes(db) == ["DIET_CONFLICT"]
    jain = make_user(db, "j@x.com", diet="jain")
    assert code_of(add_to_cart, db, jain, NOW, "D0001") == "DIET_CONFLICT"  # veg but not jain


def test_error_message_tells_the_agent_what_to_do(db) -> None:
    with pytest.raises(DomainError) as exc:
        add_to_cart(db, make_user(db, allergens=["peanut"]), NOW, "D0002")
    assert "peanut" in exc.value.message and "get_menu" in exc.value.message


def test_unknown_dish(db) -> None:
    assert code_of(add_to_cart, db, make_user(db), NOW, "D9999") == "DISH_NOT_FOUND"


def test_closed_restaurant_blocked_even_in_advisory(db) -> None:
    assert code_of(add_to_cart, db, make_user(db), NOW, "D0301") == "RESTAURANT_CLOSED"
    assert audit_codes(db) == ["RESTAURANT_CLOSED"]


def test_outside_hours_advisory_warns_strict_blocks(db, monkeypatch) -> None:
    user = make_user(db)
    view = add_to_cart(db, user, NOW, "D0201")  # Night Owl, closed now (12:00)
    assert any("Closed now" in w for w in view.warnings) and view.is_orderable
    clear_cart(db, user, NOW)
    monkeypatch.setattr(get_settings(), "hours_policy", "strict")
    assert code_of(add_to_cart, db, user, NOW, "D0201") == "RESTAURANT_OUTSIDE_HOURS"


def test_cross_city_warn_vs_strict(db, monkeypatch) -> None:
    user = make_user(db)
    view = add_to_cart(db, user, NOW, "D0401")  # Mumbai restaurant
    assert any("different city" in w for w in view.warnings)
    clear_cart(db, user, NOW)
    monkeypatch.setattr(get_settings(), "cross_city_policy", "strict")
    assert code_of(add_to_cart, db, user, NOW, "D0401") == "CROSS_CITY_NOT_ALLOWED"


def test_cart_restaurant_mismatch_and_replace(db) -> None:
    user = make_user(db)
    add_to_cart(db, user, NOW, "D0001")
    assert code_of(add_to_cart, db, user, NOW, "D0101") == "CART_RESTAURANT_MISMATCH"
    assert [i.dish_id for i in get_cart(db, user, NOW).items] == ["D0001"]
    view = add_to_cart(db, user, NOW, "D0101", replace_cart=True)
    assert view.restaurant_id == "R002" and [i.dish_id for i in view.items] == ["D0101"]


def test_qty_bounds_and_summing_with_cap(db) -> None:
    user = make_user(db)
    for bad in (0, -1, 21):
        assert code_of(add_to_cart, db, user, NOW, "D0001", qty=bad) == "QTY_INVALID"
    add_to_cart(db, user, NOW, "D0001", qty=15)
    view = add_to_cart(db, user, NOW, "D0001", qty=4)
    assert view.items[0].qty == 19  # summed
    view = add_to_cart(db, user, NOW, "D0001", qty=5)
    assert view.items[0].qty == 20 and any("capped" in w for w in view.warnings)


def test_max_total_violation_changes_nothing(db) -> None:
    user = make_user(db)
    add_to_cart(db, user, NOW, "D0001", max_total=200)  # 120 + 25 = 145
    assert code_of(add_to_cart, db, user, NOW, "D0005") == "OVER_MAX_TOTAL"  # +200
    view = get_cart(db, user, NOW)
    assert (
        [i.dish_id for i in view.items] == ["D0001"] and view.total == 145 and view.max_total == 200
    )


def test_max_total_on_first_add_is_enforced_and_nothing_created(db) -> None:
    user = make_user(db, diet="nonveg")
    assert code_of(add_to_cart, db, user, NOW, "D0004", max_total=100) == "OVER_MAX_TOTAL"
    assert line_count(db) == 0
    assert db.scalar(select(Cart.max_total)) is None  # the failed attempt didn't set a budget


def test_update_item_and_remove(db) -> None:
    user = make_user(db)
    add_to_cart(db, user, NOW, "D0001", qty=1, max_total=500)
    assert update_cart_item(db, user, NOW, "D0001", 3).subtotal == 360
    assert code_of(update_cart_item, db, user, NOW, "D0001", 21) == "QTY_INVALID"
    assert code_of(update_cart_item, db, user, NOW, "D0007", 1) == "DISH_NOT_FOUND"
    view = update_cart_item(db, user, NOW, "D0001", 0)
    assert view.items == [] and view.restaurant_id is None


def test_update_over_budget_rolls_back(db) -> None:
    user = make_user(db)
    add_to_cart(db, user, NOW, "D0001", qty=1, max_total=300)
    assert code_of(update_cart_item, db, user, NOW, "D0001", 3) == "OVER_MAX_TOTAL"  # 385 > 300
    assert get_cart(db, user, NOW).items[0].qty == 1


def test_clear_cart_resets_budget(db) -> None:
    user = make_user(db)
    add_to_cart(db, user, NOW, "D0001", max_total=500)
    view = clear_cart(db, user, NOW)
    assert view.items == [] and view.max_total is None and view.restaurant_id is None


def test_warnings_price_change_and_default_budget(db) -> None:
    from sqlalchemy import update

    from app.models import Dish

    user = make_user(db, default_budget=100)
    add_to_cart(db, user, NOW, "D0001")
    view = get_cart(db, user, NOW)
    assert any("default budget" in w for w in view.warnings)
    db.execute(update(Dish).where(Dish.id == "D0001").values(price=150))
    db.commit()
    try:
        view = get_cart(db, user, NOW)
        assert (
            view.items[0].current_price == 150 and view.subtotal == 150
        )  # charged at current price
        assert any("changed" in w for w in view.warnings)
    finally:
        db.execute(update(Dish).where(Dish.id == "D0001").values(price=120))
        db.commit()


def test_explicit_max_total_suppresses_default_budget_warning(db) -> None:
    user = make_user(db, default_budget=100)
    view = add_to_cart(db, user, NOW, "D0001", max_total=400)
    assert not any("default budget" in w for w in view.warnings)


def test_unverifiable_allergen_warning_in_cart(db) -> None:
    user = make_user(db, allergens=["sesame"])
    assert any("sesame" in w for w in add_to_cart(db, user, NOW, "D0001").warnings)

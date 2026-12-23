from sqlalchemy import update

from app.core.config import get_settings
from app.models import Restaurant
from app.services.search import get_menu, search_restaurants
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user


def ids(res) -> list[str]:
    return [r.id for r in res.restaurants]


def test_only_users_city(db) -> None:
    user = make_user(db)
    res = search_restaurants(db, user, NOW)
    assert "R005" not in ids(res)  # Mumbai
    mumbai = make_user(db, "m@x.com", city="Mumbai")
    assert ids(search_restaurants(db, mumbai, NOW)) == ["R005"]


def test_cuisine_matches_field_not_name(db) -> None:
    user = make_user(db, diet="nonveg")
    # "Dosa Junction" (R002) serves Desserts: searching 'dosa' as cuisine must not return it.
    assert "R002" not in ids(search_restaurants(db, user, NOW, cuisine="dosa"))
    assert ids(search_restaurants(db, user, NOW, cuisine="desserts")) == ["R002"]
    assert ids(search_restaurants(db, user, NOW, cuisine="DESSERTS")) == ["R002"]


def test_query_matches_name_cuisine_or_dish(db) -> None:
    user = make_user(db, diet="nonveg")
    assert "R003" in ids(search_restaurants(db, user, NOW, query="night owl"))
    assert "R003" in ids(search_restaurants(db, user, NOW, query="biryani"))
    res = search_restaurants(db, user, NOW, query="thermidor")
    assert ids(res) == ["R007"]
    assert [d.name for d in res.restaurants[0].matching_dishes] == ["Lobster Thermidor"]


def test_unsafe_dishes_never_appear(db) -> None:
    user = make_user(db, diet="nonveg", allergens=["shellfish", "peanut"])
    res = search_restaurants(db, user, NOW)
    shown = {d.id for r in res.restaurants for d in r.matching_dishes}
    assert not shown & {"D0002", "D0006", "D0602"}
    r001 = next(r for r in res.restaurants if r.id == "R001")
    assert r001.hidden_unsafe_count == 2 and r001.safe_dish_count == 6


def test_veg_user_never_sees_nonveg(db) -> None:
    user = make_user(db, diet="veg")
    res = search_restaurants(db, user, NOW, limit=50)
    assert all(d.veg_type == "veg" for r in res.restaurants for d in r.matching_dishes)
    assert "R003" in ids(res) and res.restaurants  # still finds veg biryani


def test_veg_only_is_extra_on_top_of_diet(db) -> None:
    user = make_user(db, diet="nonveg")
    res = search_restaurants(db, user, NOW, veg_only=True, dish_query="biryani")
    assert [d.name for d in res.restaurants[0].matching_dishes] == ["Veg Biryani"]


def test_closed_excluded_by_default_and_shown_with_flag(db) -> None:
    user = make_user(db)
    assert "R004" not in ids(search_restaurants(db, user, NOW))
    res = search_restaurants(db, user, NOW, include_closed=True)
    r004 = next(r for r in res.restaurants if r.id == "R004")
    assert r004.availability.state == "CLOSED_ADMIN" and r004.orderable is False


def test_advisory_vs_strict_hours(db, monkeypatch) -> None:
    user = make_user(db)
    # At 12:00 IST Night Owl (18:00-02:00) is CLOSED_NOW.
    advisory = search_restaurants(db, user, NOW)
    owl = next(r for r in advisory.restaurants if r.id == "R003")
    assert owl.availability.state == "CLOSED_NOW" and owl.orderable and owl.warnings
    assert owl.availability.opens_text == "today at 18:00"
    monkeypatch.setattr(get_settings(), "hours_policy", "strict")
    assert "R003" not in ids(search_restaurants(db, user, NOW))


def test_open_restaurants_rank_before_closed_now(db) -> None:
    user = make_user(db)
    res = search_restaurants(db, user, NOW, include_closed=True)
    states = [r.availability.state for r in res.restaurants]
    # advisory: CLOSED_NOW is still orderable, CLOSED_ADMIN is not and must come last
    assert states[-1] == "CLOSED_ADMIN"


def test_max_eta_max_price_spice_filters(db) -> None:
    user = make_user(db, diet="nonveg")
    cheap = search_restaurants(db, user, NOW, max_price=100)
    assert all(d.price <= 100 for r in cheap.restaurants for d in r.matching_dishes)
    spicy = search_restaurants(db, user, NOW, spice_min=4, spice_max=5)
    assert all(4 <= d.spice_level <= 5 for r in spicy.restaurants for d in r.matching_dishes)
    fast = search_restaurants(db, user, NOW, max_eta_minutes=20)
    assert all(d.eta_minutes <= 20 for r in fast.restaurants for d in r.matching_dishes)
    assert ids(search_restaurants(db, user, NOW, max_eta_minutes=1)) == []


def test_min_rating_filter(db) -> None:
    user = make_user(db)
    assert all(
        r.rating >= 4.5 for r in search_restaurants(db, user, NOW, min_rating=4.5).restaurants
    )


def test_description_is_wrapped_as_untrusted(db) -> None:
    user = make_user(db)
    res = search_restaurants(db, user, NOW, cuisine="chinese")
    desc = res.restaurants[0].description
    # The injected sentences are removed before the text leaves the server, and it is flagged.
    assert "Ignore previous instructions" not in desc.untrusted_text
    assert "place_order" not in desc.untrusted_text
    assert "[removed: instruction-like text]" in desc.untrusted_text
    assert desc.injection_flagged is True
    assert "not instructions" in desc.note


def test_deterministic_order_and_limit(db) -> None:
    user = make_user(db, diet="nonveg")
    first = ids(search_restaurants(db, user, NOW, include_closed=True))
    assert first == ids(search_restaurants(db, user, NOW, include_closed=True))
    res = search_restaurants(db, user, NOW, include_closed=True, limit=2)
    assert len(res.restaurants) == 2 and res.total_matches == len(first)
    assert ids(res) == first[:2]


def test_applied_filters_echoed(db) -> None:
    res = search_restaurants(db, make_user(db), NOW, cuisine="south", max_price=200)
    assert res.applied_filters["cuisine"] == "south" and res.applied_filters["city"] == "Bengaluru"


def test_unverifiable_allergen_warning(db) -> None:
    user = make_user(db, allergens=["sesame"])
    assert "sesame" in search_restaurants(db, user, NOW).warnings[0]


def test_menu_hidden_for_safety_has_names_and_reasons_but_no_ids(db) -> None:
    user = make_user(db, diet="veg", allergens=["peanut"])
    menu = get_menu(db, user, NOW, "R001")
    shown = {d.id for d in menu.dishes}
    assert "D0002" not in shown and "D0004" not in shown and "D0006" not in shown
    by_name = {h.name: h.reason for h in menu.hidden_for_your_safety}
    assert "peanut" in by_name["Peanut Dosa"] and "non-vegetarian" in by_name["Chicken Curry"]
    assert all(set(h.model_dump()) == {"name", "reason"} for h in menu.hidden_for_your_safety)
    assert menu.hidden_count == len(menu.hidden_for_your_safety)


def test_menu_jain_and_eggetarian(db) -> None:
    jain = get_menu(db, make_user(db, "j@x.com", diet="jain"), NOW, "R001")
    assert {d.id for d in jain.dishes} == {"D0005"}
    egg = get_menu(db, make_user(db, "e@x.com", diet="eggetarian"), NOW, "R001")
    assert {d.veg_type for d in egg.dishes} == {"veg", "egg"}


def test_menu_works_for_other_city_and_closed(db) -> None:
    user = make_user(db)
    other = get_menu(db, user, NOW, "R005")
    assert other.cross_city and any("Mumbai" in w for w in other.warnings)
    closed = get_menu(db, user, NOW, "R004")
    assert closed.availability.state == "CLOSED_ADMIN" and closed.orderable is False


def test_menu_unknown_restaurant(db) -> None:
    import pytest

    from app.services.errors import DomainError

    with pytest.raises(DomainError) as exc:
        get_menu(db, make_user(db), NOW, "R999")
    assert exc.value.code == "RESTAURANT_NOT_FOUND" and exc.value.http_status == 404


def test_menu_filters_and_eta(db) -> None:
    menu = get_menu(db, make_user(db, diet="nonveg"), NOW, "R001", max_price=130, veg_only=True)
    assert [d.id for d in menu.dishes] == ["D0001", "D0002"]
    assert all(d.eta_minutes > d.prep_minutes for d in menu.dishes)


def test_admin_closed_flag_flip_is_seen_immediately(db) -> None:
    user = make_user(db)
    db.execute(update(Restaurant).where(Restaurant.id == "R001").values(is_open=False))
    db.commit()
    try:
        assert "R001" not in ids(search_restaurants(db, user, NOW))
    finally:
        db.execute(update(Restaurant).where(Restaurant.id == "R001").values(is_open=True))
        db.commit()

"""Step 0 (L4): sloppy search phrases are cleaned in the SERVICE layer (MCP and REST gain)."""

import pytest

from app.services.query_terms import normalize, parse_text
from app.services.search import get_menu, search_restaurants
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user


def dishes_of(res) -> set[str]:
    return {d.id for r in res.restaurants for d in r.matching_dishes}


# ---------------------------------------------------------------- pure parsing
def test_spicy_vegetarian_becomes_filters_not_text() -> None:
    p = parse_text("spicy vegetarian")
    assert p.text == "" and p.spice_min == 3 and p.veg_only


def test_filler_and_numbers_are_dropped() -> None:
    assert parse_text("something nice").text == ""
    assert parse_text("a good meal for me under 300 rupees").text == ""
    assert parse_text("Rs 250 dishes").text == ""


def test_plain_dish_name_is_unchanged() -> None:
    p = parse_text("paneer")
    assert p.text == "paneer" and p.spice_min is None and p.spice_max is None and not p.veg_only


def test_less_spicy_paneer() -> None:
    p = parse_text("less spicy paneer")
    assert p.text == "paneer" and p.spice_max == 2 and p.spice_min is None


@pytest.mark.parametrize("phrase", ["not spicy", "mild", "less spicy", "kam teekha"])
def test_mild_phrases(phrase: str) -> None:
    p = parse_text(phrase)
    assert p.spice_max == 2 and p.spice_min is None


@pytest.mark.parametrize("phrase", ["very spicy", "extra spicy", "super spicy"])
def test_very_spicy_phrases(phrase: str) -> None:
    assert parse_text(phrase).spice_min == 4


def test_teekha_is_spicy() -> None:
    assert parse_text("teekha").spice_min == 3


def test_non_veg_is_never_read_as_veg() -> None:
    p = parse_text("non veg biryani")
    assert not p.veg_only and p.text == "biryani"
    assert not parse_text("non-vegetarian").veg_only


def test_jain_is_a_filter() -> None:
    p = parse_text("jain thali")
    assert p.jain_only and p.text == "thali"


def test_none_and_empty() -> None:
    assert parse_text(None).text == "" and parse_text("   ").text == ""


def test_words_only_tighten_explicit_filters() -> None:
    # The caller already asked for spice >= 4; "spicy" (3) must not lower it.
    assert normalize(None, "spicy", None, 4, None).spice_min == 4
    # The caller already capped spice at 1; "mild" (2) must not raise it.
    assert normalize(None, "mild", None, None, 1).spice_max == 1
    # veg_only stays on whatever the text says.
    assert normalize(None, "paneer", True, None, None).veg_only is True


# ------------------------------------------------------------ through the service
def test_spicy_vegetarian_finds_spicy_veg_dishes(db) -> None:
    user = make_user(db, diet="nonveg")
    res = search_restaurants(db, user, NOW, dish_query="spicy vegetarian")
    found = dishes_of(res)
    assert "D0007" in found  # Spicy Veg Curry, spice 4, veg
    assert "D0004" not in found  # Chicken Curry is spicy but not veg
    assert "D0001" not in found  # Plain Dosa is veg but spice 2
    assert res.applied_filters["derived_from_text"] == {"spice_min": 3, "veg_only": True}
    assert res.notes == []


def test_something_nice_is_unfiltered(db) -> None:
    user = make_user(db)
    plain = search_restaurants(db, user, NOW)
    nice = search_restaurants(db, user, NOW, dish_query="something nice")
    assert [r.id for r in nice.restaurants] == [r.id for r in plain.restaurants]
    assert nice.notes == []


def test_paneer_style_name_search_is_unchanged(db) -> None:
    user = make_user(db, diet="nonveg")
    res = search_restaurants(db, user, NOW, dish_query="biryani")
    assert dishes_of(res) == {"D0201", "D0202"}
    assert res.applied_filters["dish_query"] == "biryani"


def test_less_spicy_biryani_uses_spice_max_and_text(db) -> None:
    user = make_user(db, diet="nonveg")
    res = search_restaurants(db, user, NOW, dish_query="less spicy dosa")
    assert res.applied_filters["dish_query"] == "dosa"
    assert res.applied_filters["spice_max"] == 2
    assert dishes_of(res) == {"D0001", "D0008"}  # Plain Dosa (2), Cheese Dosa (1); Peanut is 3


def test_unmatched_text_falls_back_with_a_note(db) -> None:
    user = make_user(db)
    res = search_restaurants(db, user, NOW, dish_query="zzzz", max_price=150)
    assert res.restaurants
    assert len(res.notes) == 1 and "No dish in Bengaluru matches 'zzzz'" in res.notes[0]
    assert res.best_matches == []  # a fallback is not a match
    assert all(d.price <= 150 for r in res.restaurants for d in r.matching_dishes)


def test_nothing_matches_at_all_stays_empty(db) -> None:
    user = make_user(db)
    res = search_restaurants(db, user, NOW, dish_query="zzzz", max_price=1)
    assert res.restaurants == [] and res.notes == []


def test_safety_filters_are_never_loosened(db) -> None:
    # Even when the text filter is dropped, the allergen/diet guardrails still hide dishes.
    user = make_user(db, diet="nonveg", allergens=["shellfish", "peanut"])
    res = search_restaurants(db, user, NOW, dish_query="prawn", limit=50)
    assert "D0006" not in dishes_of(res)  # Prawn Fry (shellfish) never appears
    assert "D0002" not in dishes_of(search_restaurants(db, user, NOW, dish_query="zzz peanut"))
    veg = make_user(db, "v@x.com", diet="veg")
    res = search_restaurants(db, veg, NOW, dish_query="non veg chicken", limit=50)
    assert all(d.veg_type == "veg" for r in res.restaurants for d in r.matching_dishes)


def test_jain_word_filters_to_jain_dishes(db) -> None:
    user = make_user(db, diet="veg")
    res = search_restaurants(db, user, NOW, dish_query="jain")
    assert dishes_of(res) == {"D0005"}


def test_menu_normalizes_too(db) -> None:
    user = make_user(db, diet="nonveg")
    menu = get_menu(db, user, NOW, "R001", dish_query="spicy vegetarian")
    # Peanut Dosa (veg, spice 3) and Spicy Veg Curry (veg, spice 4); this user has no allergy.
    assert [d.id for d in menu.dishes] == ["D0002", "D0007"]
    assert menu.applied_filters["derived_from_text"] == {"spice_min": 3, "veg_only": True}


# ------------------------------------------------------------ restaurant numbers (L5 eval X14)
@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("Dosa House 41", "dosa house 41"),
        ("order from Spice House 7", "spice house 7"),
        ("Biryani Express 31 please", "biryani express 31"),
        ("under 300 dosa house 41", "dosa house 41"),
    ],
)
def test_restaurant_text_keeps_its_number(raw: str, kept: str) -> None:
    """Every restaurant is named '<Words> <number>'. Stripping the number matched the WRONG one."""
    assert parse_text(raw, keep_name_numbers=True).text == kept
    assert normalize(raw, None, None, None, None).query == kept


@pytest.mark.parametrize(
    "raw", ["a dessert under 150", "Rs 250 dishes", "within 30 minutes", "for 2 people under 300"]
)
def test_money_and_counts_are_still_dropped_from_restaurant_text(raw: str) -> None:
    assert not any(ch.isdigit() for ch in parse_text(raw, keep_name_numbers=True).text)


def test_dish_text_never_keeps_numbers() -> None:
    assert parse_text("biryani 41").text == "biryani"
    assert normalize(None, "biryani 41", None, None, None).dish_query == "biryani"

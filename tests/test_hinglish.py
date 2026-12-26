"""Hinglish as a first-class input: allergen words, budgets, query words and plain yes/no."""

import pytest

from app.agent.policy import is_explicit_yes, stated_allergens, stated_budget
from app.services.allergens import normalize_allergens
from app.services.query_terms import normalize, parse_text


# ------------------------------------------------------------------ allergen words
@pytest.mark.parametrize(
    ("word", "canonical"),
    [
        ("mungfali", "peanut"), ("moongfali", "peanut"), ("singdana", "peanut"),
        ("kaju", "tree_nut"), ("badam", "tree_nut"), ("akhrot", "tree_nut"),
        ("pista", "tree_nut"), ("doodh", "dairy"), ("dahi", "dairy"), ("paneer", "dairy"),
        ("ghee", "dairy"), ("makkhan", "dairy"), ("malai", "dairy"), ("cheese", "dairy"),
        ("anda", "egg"), ("ande", "egg"), ("gehu", "gluten"), ("atta", "gluten"),
        ("maida", "gluten"), ("jhinga", "shellfish"), ("prawn", "shellfish"),
        ("kekda", "shellfish"), ("soya", "soy"),
    ],
)  # fmt: skip
def test_hinglish_allergen_words_map_to_the_canonical_allergen(word: str, canonical: str) -> None:
    assert normalize_allergens([word]) == ([canonical], [])  # also feeds the profile


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("mujhe mungfali se allergy hai", ["peanut"]),
        ("mujhe kaju se allergy hai, kuch meetha batao", ["tree_nut"]),
        ("doodh se allergic hoon", ["dairy"]),
        ("anda nahi chahiye", ["egg"]),
        ("jhinga mat khana", ["shellfish"]),
        ("no kaju please", ["tree_nut"]),
        ("kuch teekha chahiye 300 ke andar", []),  # nothing to avoid: no false allergen
        ("paneer tikka chahiye", []),  # naming a dish is not an allergy
    ],
)
def test_session_allergens_from_hinglish(text: str, expected: list[str]) -> None:
    assert stated_allergens(text) == expected


# ------------------------------------------------------------------ budget
@pytest.mark.parametrize(
    "text",
    [
        "300 ke andar", "kuch teekha chahiye 300 ke andar, jaldi", "300 se kam", "300 tak",
        "₹300 max", "rs 300 max", "300 rupaye mein", "300 rupees tak", "budget 300",
        "under 300",
    ],
)  # fmt: skip
def test_hinglish_budget_phrases_give_300(text: str) -> None:
    assert stated_budget(text) == 300


@pytest.mark.parametrize(
    "text", ["30 minute mein", "jaldi chahiye", "2 log hain", "kuch meetha", "5 mein se"]
)
def test_times_and_counts_are_not_budgets(text: str) -> None:
    assert stated_budget(text) is None


# ------------------------------------------------------------------ query words
def test_teekha_means_spicy_and_halka_means_mild_and_never_the_other_way() -> None:
    assert parse_text("kuch teekha chahiye").spice_min == 3
    assert parse_text("teekhi biryani").spice_min == 3
    assert parse_text("kam teekha").spice_max == 2
    assert parse_text("halka khana").spice_max == 2
    assert parse_text("bahut halki si dish").spice_max == 2
    both = normalize("teekha", "halka", None, None, None)  # contradictory: both tighten
    assert both.spice_min == 3 and both.spice_max == 2


def test_meetha_means_the_desserts_cuisine_unless_one_is_given() -> None:
    assert normalize(None, "kuch meetha", None, None, None).cuisine == "Desserts"
    assert normalize(None, "mithai", None, None, None).cuisine == "Desserts"
    assert normalize(None, "meetha", None, None, None, cuisine="Chinese").cuisine == "Chinese"


def test_jaldi_and_clear_minutes_set_a_delivery_limit_only_when_clear() -> None:
    assert normalize(None, "jaldi", None, None, None).max_eta_minutes == 30
    assert normalize(None, "teekha 30 minute mein", None, None, None).max_eta_minutes == 30
    assert normalize(None, "teekha 20 minute mein jaldi", None, None, None).max_eta_minutes == 20
    # tighten only: an explicit stricter limit is never loosened
    assert normalize(None, "jaldi", None, None, None, max_eta_minutes=15).max_eta_minutes == 15
    assert normalize(None, "biryani", None, None, None).max_eta_minutes is None
    assert normalize(None, "minutes", None, None, None).max_eta_minutes is None


def test_shakahari_means_veg_only_and_the_filler_words_leave_the_dish_text_clean() -> None:
    assert parse_text("shakahari khana").veg_only is True
    parsed = parse_text("mujhe kuch teekha chahiye 300 ke andar jaldi")
    assert parsed.text == "" and parsed.spice_min == 3 and parsed.max_eta_minutes == 30
    assert parse_text("mujhe paneer tikka chahiye").text == "paneer tikka"
    assert parse_text("non veg biryani").veg_only is False  # "non veg" is never read as veg


# ------------------------------------------------------------------ yes and no
@pytest.mark.parametrize(
    "text",
    ["haan ji", "bilkul", "kar do bhai", "theek hai kar do", "confirm karo", "haan, order kar do",
     "Haan, order kar do", "haan ji bilkul"],
)  # fmt: skip
def test_hinglish_yes(text: str) -> None:
    assert is_explicit_yes(text), text


@pytest.mark.parametrize(
    "text",
    ["nahi", "mat karo", "ruko", "abhi nahi", "Abhi nahi", "cancel karo", "nahi nahi",
     "haan par kam karo", "haan lekin do kar do", "rehne do"],
)  # fmt: skip
def test_hinglish_no_is_never_a_yes(text: str) -> None:
    assert not is_explicit_yes(text), text

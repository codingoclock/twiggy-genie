"""Hindi voice input arrives in Devanagari; the Hinglish rules must understand it."""

import pytest

from app.agent import policy
from app.services.allergens import normalize_allergens
from app.services.devanagari import to_latin
from app.services.query_terms import parse_text


def test_roman_text_is_untouched() -> None:
    for text in ("haan kar do", "a veg biryani under 300", "", "yes ✅"):
        assert to_latin(text) == text


def test_words_and_digits_are_swapped() -> None:
    assert to_latin("हाँ कर दो") == "haan kar do"
    assert to_latin("कुछ तीखा चाहिए ३०० के अंदर") == "kuch teekha chahiye 300 ke andar"
    assert to_latin("unknown शब्द") == "unknown शब्द"  # words we do not know stay as they are


@pytest.mark.parametrize("text", ["हाँ", "हां", "हाँ जी", "ठीक है", "हाँ कर दो", "बिल्कुल", "पक्का"])
def test_a_spoken_hindi_yes_is_a_yes(text: str) -> None:
    assert policy.is_explicit_yes(text), text


@pytest.mark.parametrize(
    "text",
    ["नहीं", "हाँ पर दो कर दो", "दो कर दो", "हाँ लेकिन पनीर नहीं", "क्या यह तीखा है?", "ठीक है, रुको"],
)
def test_other_hindi_is_not_a_yes(text: str) -> None:
    assert not policy.is_explicit_yes(text), text


def test_make_it_two_in_hindi_is_not_a_yes_but_a_number() -> None:
    assert to_latin("दो कर दो") == "2 kar do"
    assert not policy.is_explicit_yes("दो कर दो")


def test_hindi_budget_is_found() -> None:
    assert policy.stated_budget("मुझे कुछ तीखा चाहिए ३०० के अंदर") == 300
    assert policy.stated_budget("३०० रुपये तक") == 300


def test_hindi_allergy_is_noticed() -> None:
    assert policy.stated_allergens("मूंगफली से एलर्जी है") == ["peanut"]
    assert policy.stated_allergens("काजू नहीं चाहिए") == ["tree_nut"]
    assert normalize_allergens(["मूंगफली"]) == (["peanut"], [])


def test_hindi_taste_becomes_a_spice_filter() -> None:
    parsed = parse_text("कुछ तीखा")
    assert parsed.spice_min == 3


def test_hindi_usual_is_a_reorder_request_but_make_it_two_is_not() -> None:
    assert policy.is_reorder_request("वही पुराना")
    assert policy.is_reorder_request("पहले जैसा")
    assert not policy.is_reorder_request("दो कर दो")

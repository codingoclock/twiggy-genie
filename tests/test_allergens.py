import pytest

from app.services.allergens import CANONICAL, normalize_allergens


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("peanut", "peanut"),
        ("Peanuts", "peanut"),
        ("groundnut", "peanut"),
        ("groundnuts", "peanut"),
        ("tree nuts", "tree_nut"),
        ("tree_nut", "tree_nut"),
        ("Tree-Nut", "tree_nut"),
        ("cashew", "tree_nut"),
        ("almond", "tree_nut"),
        ("walnut", "tree_nut"),
        ("pistachio", "tree_nut"),
        ("milk", "dairy"),
        ("lactose", "dairy"),
        ("cheese", "dairy"),
        ("paneer", "dairy"),
        ("ghee", "dairy"),
        ("butter", "dairy"),
        ("cream", "dairy"),
        ("curd", "dairy"),
        ("dahi", "dairy"),
        ("wheat", "gluten"),
        ("maida", "gluten"),
        ("soya", "soy"),
        ("soy sauce", "soy"),
        ("eggs", "egg"),
        ("prawns", "shellfish"),
        ("shrimp", "shellfish"),
        ("crab", "shellfish"),
        ("lobster", "shellfish"),
        ("seafood", "shellfish"),
    ],
)
def test_synonyms(word: str, expected: str) -> None:
    assert normalize_allergens([word]) == ([expected], [])


def test_nuts_means_both_peanut_and_tree_nut() -> None:
    assert normalize_allergens(["nuts"]) == (["peanut", "tree_nut"], [])


def test_whitespace_and_case_are_ignored() -> None:
    assert normalize_allergens(["  MILK  "]) == (["dairy"], [])


def test_unknown_values_are_kept_not_dropped() -> None:
    assert normalize_allergens(["peanuts", "Kryptonite"]) == (["peanut"], ["kryptonite"])


def test_result_is_sorted_and_unique() -> None:
    assert normalize_allergens(["milk", "cheese", "egg"]) == (["dairy", "egg"], [])


def test_empty_values_ignored() -> None:
    assert normalize_allergens(["", "  "]) == ([], [])


def test_canonical_set_matches_dataset() -> None:
    assert CANONICAL == {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}

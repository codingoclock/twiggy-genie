from types import SimpleNamespace

import pytest

from app.services.diet import diet_allows
from app.services.guardrails import check_dish_for_user, unverifiable_allergens


def dish(veg_type: str, jain: bool = False, allergens=(), name: str = "Dish X"):
    return SimpleNamespace(
        name=name, veg_type=veg_type, jain_friendly=jain, allergens=list(allergens)
    )


@pytest.mark.parametrize(
    ("diet", "veg_type", "jain", "expected"),
    [
        ("veg", "veg", False, True),
        ("veg", "egg", False, False),
        ("veg", "nonveg", False, False),
        ("jain", "veg", True, True),
        ("jain", "veg", False, False),
        ("jain", "egg", True, False),
        ("jain", "nonveg", True, False),
        ("eggetarian", "veg", False, True),
        ("eggetarian", "egg", False, True),
        ("eggetarian", "nonveg", False, False),
        ("nonveg", "veg", False, True),
        ("nonveg", "egg", False, True),
        ("nonveg", "nonveg", False, True),
    ],
)
def test_diet_allows_truth_table(diet: str, veg_type: str, jain: bool, expected: bool) -> None:
    assert diet_allows(diet, dish(veg_type, jain)) is expected


def test_unknown_diet_raises() -> None:
    with pytest.raises(ValueError):
        diet_allows("keto", dish("veg"))


def test_allergen_violation_names_the_allergen() -> None:
    user = SimpleNamespace(diet="nonveg", allergens=["peanut", "tree_nut"])
    violations = check_dish_for_user(user, dish("veg", allergens=["tree_nut"], name="Rasmalai"))
    assert [v.code for v in violations] == ["ALLERGEN_CONFLICT"]
    assert "tree nut" in violations[0].reason and "Rasmalai" in violations[0].reason


def test_diet_violation_names_the_diet() -> None:
    user = SimpleNamespace(diet="veg", allergens=[])
    (v,) = check_dish_for_user(user, dish("nonveg", name="Prawn Curry"))
    assert (
        v.code == "DIET_CONFLICT" and "non-vegetarian" in v.reason and "vegetarian diet" in v.reason
    )


def test_jain_violation_message() -> None:
    user = SimpleNamespace(diet="jain", allergens=[])
    (v,) = check_dish_for_user(user, dish("veg", jain=False, name="Aloo Gobi"))
    assert "not Jain-friendly" in v.reason


def test_both_violations_reported() -> None:
    user = SimpleNamespace(diet="veg", allergens=["shellfish"])
    codes = {v.code for v in check_dish_for_user(user, dish("nonveg", allergens=["shellfish"]))}
    assert codes == {"ALLERGEN_CONFLICT", "DIET_CONFLICT"}


def test_safe_dish_has_no_violations() -> None:
    assert check_dish_for_user(SimpleNamespace(diet="veg", allergens=["peanut"]), dish("veg")) == []


def test_unverifiable_allergens() -> None:
    user = SimpleNamespace(diet="veg", allergens=["peanut", "sesame", "kryptonite"])
    assert unverifiable_allergens(user) == ["kryptonite", "sesame"]

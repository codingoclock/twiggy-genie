"""Check EVERY dish in the real dataset against EVERY diet x allergen combination.

The oracle below is written independently of app code (plain rules from the brief), so
this test would catch a bug in diet_allows / check_dish_for_user.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.allergens import CANONICAL
from app.services.guardrails import ALLERGEN_CONFLICT, DIET_CONFLICT, check_dish_for_user

DISHES_FILE = Path(__file__).parent.parent / "data" / "dishes.json"

# data/ is git-ignored (it holds the organisers' dataset), so CI does not have it.
# WHY skip instead of fail: the test needs the real 3,000 dishes; locally it always runs.
pytestmark = pytest.mark.skipif(not DISHES_FILE.exists(), reason="data/dishes.json not in repo")

DISHES = json.loads(DISHES_FILE.read_text()) if DISHES_FILE.exists() else []


def oracle_diet_ok(diet: str, d: dict) -> bool:
    if diet == "veg":
        return d["veg_type"] == "veg"
    if diet == "jain":
        return d["veg_type"] == "veg" and d["jain_friendly"] is True
    if diet == "eggetarian":
        return d["veg_type"] in ("veg", "egg")
    return True  # nonveg


def test_every_dish_for_every_profile() -> None:
    assert len(DISHES) == 3000
    checked = violations_found = allergen_hits = diet_hits = 0
    for diet in ("veg", "jain", "eggetarian", "nonveg"):
        for allergen in [None, *sorted(CANONICAL)]:
            user = SimpleNamespace(diet=diet, allergens=[allergen] if allergen else [])
            for raw in DISHES:
                dish = SimpleNamespace(**raw)
                found = check_dish_for_user(user, dish)
                allergen_bad = allergen is not None and allergen in raw["allergens"]
                diet_bad = not oracle_diet_ok(diet, raw)
                codes = {v.code for v in found}
                assert (ALLERGEN_CONFLICT in codes) == allergen_bad, (diet, allergen, raw["id"])
                assert (DIET_CONFLICT in codes) == diet_bad, (diet, allergen, raw["id"])
                assert bool(found) == (allergen_bad or diet_bad)
                checked += 1
                violations_found += bool(found)
                allergen_hits += allergen_bad
                diet_hits += diet_bad
    assert checked == 4 * 8 * 3000
    print(
        f"\nEXHAUSTIVE GUARDRAIL CHECK: {checked} (dish x profile) pairs; "
        f"{violations_found} blocked ({allergen_hits} allergen conflicts, "
        f"{diet_hits} diet conflicts)"
    )

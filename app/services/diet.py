"""Diet parsing only. ENFORCING a diet on dishes is done in L2."""

from collections.abc import Sequence
from typing import Literal, Protocol

Diet = Literal["veg", "eggetarian", "jain", "nonveg"]

_ALIASES: dict[str, Diet] = {
    "veg": "veg",
    "vegetarian": "veg",
    "eggetarian": "eggetarian",
    "egg": "eggetarian",
    "ovo": "eggetarian",
    "jain": "jain",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non_veg": "nonveg",
    "non veg": "nonveg",
    "non vegetarian": "nonveg",
    "non-vegetarian": "nonveg",
}


def normalize_diet(value: str) -> Diet:
    key = " ".join(value.lower().split())
    if key not in _ALIASES:
        raise ValueError("diet must be one of: veg, eggetarian, jain, nonveg")
    return _ALIASES[key]


class DishLike(Protocol):
    """Anything with these read-only fields (ORM Dish, or a test stand-in)."""

    @property
    def name(self) -> str: ...
    @property
    def veg_type(self) -> str: ...
    @property
    def jain_friendly(self) -> bool: ...
    @property
    def allergens(self) -> Sequence[str]: ...


def diet_allows(diet: str, dish: DishLike) -> bool:
    """Does this dish fit the diet? (the single source of truth for diet rules)

    veg        -> only 'veg' dishes
    jain       -> only 'veg' dishes that are flagged jain_friendly
    eggetarian -> 'veg' or 'egg' dishes
    nonveg     -> everything
    """
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "jain":
        return dish.veg_type == "veg" and dish.jain_friendly
    if diet == "eggetarian":
        return dish.veg_type in ("veg", "egg")
    if diet == "nonveg":
        return True
    raise ValueError(f"unknown diet: {diet}")

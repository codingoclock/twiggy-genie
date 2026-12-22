"""Diet parsing only. ENFORCING a diet on dishes is done in L2."""

from typing import Literal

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

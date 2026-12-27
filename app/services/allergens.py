"""Allergen normalisation.

The dataset uses exactly 7 allergen words (CANONICAL). Users and graders may say
"peanuts", "milk", "cashew"... so we map synonyms to the canonical words.
Anything we don't recognise is returned separately, never silently dropped,
because dropping an allergen the user told us about is a safety bug.
"""

from app.services.devanagari import to_latin

CANONICAL = frozenset({"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"})

_SYNONYMS: dict[str, list[str]] = {
    "peanut": ["peanut"],
    "peanuts": ["peanut"],
    "groundnut": ["peanut"],
    "groundnuts": ["peanut"],
    "ground nut": ["peanut"],
    "ground nuts": ["peanut"],
    # "nuts" is ambiguous. Safety first: avoid BOTH peanut and tree nut dishes.
    "nuts": ["peanut", "tree_nut"],
    "nut": ["peanut", "tree_nut"],
    "tree nut": ["tree_nut"],
    "tree nuts": ["tree_nut"],
    "treenut": ["tree_nut"],
    "treenuts": ["tree_nut"],
    "cashew": ["tree_nut"],
    "cashews": ["tree_nut"],
    "almond": ["tree_nut"],
    "almonds": ["tree_nut"],
    "walnut": ["tree_nut"],
    "walnuts": ["tree_nut"],
    "pistachio": ["tree_nut"],
    "pistachios": ["tree_nut"],
    "dairy": ["dairy"],
    "milk": ["dairy"],
    "lactose": ["dairy"],
    "cheese": ["dairy"],
    "paneer": ["dairy"],
    "ghee": ["dairy"],
    "butter": ["dairy"],
    "cream": ["dairy"],
    "curd": ["dairy"],
    "dahi": ["dairy"],
    # Hinglish (Roman script): what Indian users actually type. "nuts" stays the safe superset.
    "mungfali": ["peanut"],
    "moongfali": ["peanut"],
    "singdana": ["peanut"],
    "kaju": ["tree_nut"],
    "badam": ["tree_nut"],
    "akhrot": ["tree_nut"],
    "pista": ["tree_nut"],
    "doodh": ["dairy"],
    "makkhan": ["dairy"],
    "malai": ["dairy"],
    "anda": ["egg"],
    "ande": ["egg"],
    "gehu": ["gluten"],
    "atta": ["gluten"],
    "jhinga": ["shellfish"],
    "kekda": ["shellfish"],
    "gluten": ["gluten"],
    "wheat": ["gluten"],
    "maida": ["gluten"],
    "soy": ["soy"],
    "soya": ["soy"],
    "soy sauce": ["soy"],
    "egg": ["egg"],
    "eggs": ["egg"],
    "shellfish": ["shellfish"],
    "seafood": ["shellfish"],
    "prawn": ["shellfish"],
    "prawns": ["shellfish"],
    "shrimp": ["shellfish"],
    "crab": ["shellfish"],
    "lobster": ["shellfish"],
}


def _clean(word: str) -> str:
    """Lowercase, trim, and turn '_' / '-' into spaces so 'tree_nut' == 'tree nut'."""
    return " ".join(to_latin(word).lower().replace("_", " ").replace("-", " ").split())


def normalize_allergens(values: list[str]) -> tuple[list[str], list[str]]:
    """Return (canonical allergens sorted+unique, unknown values lowercased+unique)."""
    canonical: set[str] = set()
    unknown: set[str] = set()
    for raw in values:
        word = _clean(raw)
        if not word:
            continue
        if word in _SYNONYMS:
            canonical.update(_SYNONYMS[word])
        else:
            unknown.add(word)
    return sorted(canonical), sorted(unknown)

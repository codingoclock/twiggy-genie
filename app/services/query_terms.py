"""Turn a sloppy search phrase ("spicy vegetarian", "something nice under 300") into a clean
dish-name filter plus the real filters the words were hinting at.

WHY: `dish_query` matches dish NAMES only. A model (ours or a grader's) happily sends
"spicy vegetarian" or "something nice", which match no dish name, so the search returns
nothing even though plenty of spicy veg dishes exist. Fixing it here, in the service layer,
helps MCP and REST clients alike, and it works whatever the model does.

SAFETY: the words can only TIGHTEN a search. `spice_min` is only ever raised, `spice_max`
only ever lowered, `veg_only` only switched on. The user's diet/allergen filters are applied
elsewhere (guardrails) and are never touched by this module.
"""

import re
from dataclasses import dataclass, field

# Words that say nothing about WHICH dish. Dropped from the text filter.
FILLER = frozenset(
    {
        "something", "anything", "food", "dish", "dishes", "meal", "order", "me", "some",
        "good", "nice", "tasty", "light", "a", "an", "the", "for", "under", "below", "rupees",
        "rupee", "rs", "inr", "please", "want", "i", "any", "get", "give", "find", "show",
        "within", "upto", "up", "to", "min", "mins", "minutes", "non", "nonveg",
    }
)  # fmt: skip

# Phrases first (longest meaning wins), each mapped to the filter it implies.
VERY_SPICY = re.compile(r"\b(?:very|extra|super|really)[\s-]+(?:spicy|teekha|tikha)\b")
MILD = re.compile(
    r"\b(?:not|less|low|no)[\s-]+(?:spicy|spice)\b|\bmild\b|\bkam\s+(?:teekha|spicy)\b"
)
SPICY = re.compile(r"\b(?:spicy|teekha|tikha)\b")
# "non veg" must be removed BEFORE "veg" is looked for, or "non veg biryani" would turn on veg_only.
NON_VEG = re.compile(r"\bnon[\s-]*veg(?:etarian)?\b")
VEG = re.compile(r"\b(?:pure[\s-]+veg|vegetarian|veggie|veg)\b")
JAIN = re.compile(r"\bjain\b")
NUMBER = re.compile(r"[\d₹]+")


@dataclass
class ParsedText:
    """Result of cleaning one phrase."""

    text: str = ""  # what is left to match against dish names ("" = no text filter)
    spice_min: int | None = None
    spice_max: int | None = None
    veg_only: bool = False
    jain_only: bool = False
    derived: dict[str, object] = field(default_factory=dict)  # for applied_filters


def parse_text(raw: str | None) -> ParsedText:
    """Lowercase, pull out descriptor phrases as filters, drop filler words and numbers."""
    out = ParsedText()
    if not raw:
        return out
    text = raw.lower()
    text = NON_VEG.sub(" ", text)  # never read "non veg" as "veg"
    if VERY_SPICY.search(text):
        out.spice_min = 4
        text = VERY_SPICY.sub(" ", text)
    if MILD.search(text):
        out.spice_max = 2
        text = MILD.sub(" ", text)
    if SPICY.search(text):
        out.spice_min = max(out.spice_min or 0, 3)
        text = SPICY.sub(" ", text)
    if VEG.search(text):
        out.veg_only = True
        text = VEG.sub(" ", text)
    if JAIN.search(text):
        out.jain_only = True
        text = JAIN.sub(" ", text)
    text = NUMBER.sub(" ", text)
    words = [w for w in re.findall(r"[a-z']+", text) if w not in FILLER]
    out.text = " ".join(words)
    for name in ("spice_min", "spice_max"):
        if getattr(out, name) is not None:
            out.derived[name] = getattr(out, name)
    if out.veg_only:
        out.derived["veg_only"] = True
    if out.jain_only:
        out.derived["jain_only"] = True
    return out


@dataclass
class Normalized:
    """Both text inputs cleaned, merged with the caller's explicit filters (tighten only)."""

    query: str | None
    dish_query: str | None
    veg_only: bool | None
    jain_only: bool
    spice_min: int | None
    spice_max: int | None
    derived: dict[str, object]


def normalize(
    query: str | None,
    dish_query: str | None,
    veg_only: bool | None,
    spice_min: int | None,
    spice_max: int | None,
) -> Normalized:
    """Clean `query` and `dish_query`; combine what they imply with the explicit filters."""
    parts = [parse_text(query), parse_text(dish_query)]
    derived: dict[str, object] = {}
    for p in parts:
        derived.update(p.derived)
    lows = [p.spice_min for p in parts if p.spice_min is not None]
    highs = [p.spice_max for p in parts if p.spice_max is not None]
    # Tighten only: raise the minimum, lower the maximum. Never the other way round.
    if lows:
        spice_min = max([spice_min or 0, *lows])
    if highs:
        spice_max = min([5 if spice_max is None else spice_max, *highs])
    if any(p.veg_only for p in parts):
        veg_only = True
    return Normalized(
        query=parts[0].text or None,
        dish_query=parts[1].text or None,
        veg_only=veg_only,
        jain_only=any(p.jain_only for p in parts),
        spice_min=spice_min,
        spice_max=spice_max,
        derived=derived,
    )

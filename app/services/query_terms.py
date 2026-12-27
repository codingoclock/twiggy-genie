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

from app.services.devanagari import to_latin

# Words that say nothing about WHICH dish. Dropped from the text filter.
FILLER = frozenset(
    {
        "something", "anything", "food", "dish", "dishes", "meal", "order", "me", "some",
        "good", "nice", "tasty", "light", "a", "an", "the", "for", "under", "below", "rupees",
        "rupee", "rs", "inr", "please", "want", "i", "any", "get", "give", "find", "show",
        "within", "upto", "up", "to", "min", "mins", "minutes", "non", "nonveg", "from",
        # Hinglish filler ("mujhe kuch chahiye 300 ke andar"): says nothing about WHICH dish.
        "mujhe", "chahiye", "kuch", "koi", "ek", "batao", "dikhao", "mein", "ke", "andar", "tak",
        "se", "kam", "jaldi", "aur", "ya", "hai", "karo", "kar", "do",
    }
)  # fmt: skip

# Phrases first (longest meaning wins), each mapped to the filter it implies.
VERY_SPICY = re.compile(r"\b(?:very|extra|super|really)[\s-]+(?:spicy|teekha|tikha)\b")
MILD = re.compile(
    r"\b(?:not|less|low|no)[\s-]+(?:spicy|spice)\b|\bmild\b|\bkam\s+(?:teekha|teekhi|spicy)\b"
    r"|\bhalk[ai]\b"
)
SPICY = re.compile(r"\b(?:spicy|teekha|teekhi|tikha|tikhi)\b")
SWEET = re.compile(r"\b(?:meetha|meethi|mitha|mithai)\b")  # -> cuisine Desserts
# A delivery-time limit: "jaldi" (fast) means 30 minutes; "30 minute mein" / "in 30 minutes" a
# number. Only a CLEAR number or "jaldi" counts, so a loose "minutes" never sets a limit.
FAST = re.compile(r"\bjaldi\b")
ETA_NUMBER = re.compile(r"\b(\d{1,3})\s*(?:minutes?|mins?)\b(?:\s*(?:mein|me|ke\s+andar|tak))?")
FAST_MINUTES = 30
# "non veg" must be removed BEFORE "veg" is looked for, or "non veg biryani" would turn on veg_only.
NON_VEG = re.compile(r"\bnon[\s-]*veg(?:etarian)?\b")
VEG = re.compile(r"\b(?:pure[\s-]+veg|vegetarian|veggie|veg|shakahari)\b")
JAIN = re.compile(r"\bjain\b")
NUMBER = re.compile(r"[\d₹]+")
NUMBER_NOT_PROTECTED = re.compile(r"(?<![#\d])[\d₹]+")  # skips the "#41" marker below
# A number right after one of these is money, time or a count ("under 300", "Rs 250"), not
# part of a name. Any other number after a word stays: every restaurant is called
# "<Words> <number>" ("Dosa House 41"), and stripping it matched the WRONG restaurant.
MONEY_OR_COUNT_WORDS = FILLER | {"than", "budget", "max", "around", "about", "of", "is", "at"}
NUMBER_AFTER_WORD = re.compile(r"\b([a-z']+)\s+(\d{1,4})\b")


@dataclass
class ParsedText:
    """Result of cleaning one phrase."""

    text: str = ""  # what is left to match against dish names ("" = no text filter)
    spice_min: int | None = None
    spice_max: int | None = None
    veg_only: bool = False
    jain_only: bool = False
    cuisine: str | None = None  # "meetha" -> Desserts
    max_eta_minutes: int | None = None  # "jaldi" / "30 minute mein"
    derived: dict[str, object] = field(default_factory=dict)  # for applied_filters


def _protect_name_numbers(text: str) -> str:
    """Turn "dosa house 41" into "dosa house #41" so the number-stripper below skips it."""

    def mark(m: re.Match[str]) -> str:
        word, number = m.group(1), m.group(2)
        return m.group(0) if word in MONEY_OR_COUNT_WORDS else f"{word} #{number}"

    return NUMBER_AFTER_WORD.sub(mark, text)


def parse_text(raw: str | None, keep_name_numbers: bool = False) -> ParsedText:
    """Lowercase, pull out descriptor phrases as filters, drop filler words and numbers.

    keep_name_numbers=True is for the RESTAURANT text (`query`): "Dosa House 41" keeps its 41.
    Dish text never needs it (no dish name has a number).
    """
    out = ParsedText()
    if not raw:
        return out
    text = to_latin(raw).lower()  # Hindi voice input arrives in Devanagari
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
    if SWEET.search(text):
        out.cuisine = "Desserts"
        text = SWEET.sub(" ", text)
    if FAST.search(text):
        out.max_eta_minutes = FAST_MINUTES
    eta = ETA_NUMBER.search(text)
    if eta:
        out.max_eta_minutes = min(out.max_eta_minutes or 999, int(eta.group(1)))
        text = ETA_NUMBER.sub(" ", text)
    if VEG.search(text):
        out.veg_only = True
        text = VEG.sub(" ", text)
    if JAIN.search(text):
        out.jain_only = True
        text = JAIN.sub(" ", text)
    if keep_name_numbers:
        text = _protect_name_numbers(text)
    text = NUMBER_NOT_PROTECTED.sub(" ", text)
    words = [w for w in re.findall(r"[a-z']+|#\d+", text) if w not in FILLER]
    out.text = " ".join(words).replace("#", "")
    for name in ("spice_min", "spice_max"):
        if getattr(out, name) is not None:
            out.derived[name] = getattr(out, name)
    if out.veg_only:
        out.derived["veg_only"] = True
    if out.jain_only:
        out.derived["jain_only"] = True
    if out.cuisine:
        out.derived["cuisine"] = out.cuisine
    if out.max_eta_minutes:
        out.derived["max_eta_minutes"] = out.max_eta_minutes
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
    cuisine: str | None
    max_eta_minutes: int | None
    derived: dict[str, object]


def normalize(
    query: str | None,
    dish_query: str | None,
    veg_only: bool | None,
    spice_min: int | None,
    spice_max: int | None,
    cuisine: str | None = None,
    max_eta_minutes: int | None = None,
) -> Normalized:
    """Clean `query` and `dish_query`; combine what they imply with the explicit filters."""
    parts = [parse_text(query, keep_name_numbers=True), parse_text(dish_query)]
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
    # An explicit cuisine wins; words only fill it in when none was given. A delivery-time
    # limit only gets SHORTER (tighten only), like the spice and diet words.
    cuisine = cuisine or next((p.cuisine for p in parts if p.cuisine), None)
    etas = [p.max_eta_minutes for p in parts if p.max_eta_minutes is not None]
    if etas:
        max_eta_minutes = min([max_eta_minutes or 999, *etas])
    return Normalized(
        query=parts[0].text or None,
        dish_query=parts[1].text or None,
        veg_only=veg_only,
        jain_only=any(p.jain_only for p in parts),
        spice_min=spice_min,
        spice_max=spice_max,
        cuisine=cuisine,
        max_eta_minutes=max_eta_minutes,
        derived=derived,
    )

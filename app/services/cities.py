"""City name normalisation (aliases, case-insensitive)."""

CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]

_ALIASES = {
    "bangalore": "Bengaluru",
    "bombay": "Mumbai",
    "new delhi": "Delhi",
    "madras": "Chennai",
    "poona": "Pune",
    "hyd": "Hyderabad",
}
_BY_LOWER = {c.lower(): c for c in CITIES}


def normalize_city(value: str) -> str:
    key = " ".join(value.lower().split())
    if key in _BY_LOWER:
        return _BY_LOWER[key]
    if key in _ALIASES:
        return _ALIASES[key]
    raise ValueError("city must be one of: " + ", ".join(CITIES))

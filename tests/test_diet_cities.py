import pytest

from app.services.cities import CITIES, normalize_city
from app.services.diet import normalize_diet


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("veg", "veg"),
        ("Vegetarian", "veg"),
        ("eggetarian", "eggetarian"),
        ("EGG", "eggetarian"),
        ("ovo", "eggetarian"),
        ("jain", "jain"),
        ("nonveg", "nonveg"),
        ("Non-Veg", "nonveg"),
        ("non_veg", "nonveg"),
        ("non vegetarian", "nonveg"),
    ],
)
def test_diet_aliases(raw: str, expected: str) -> None:
    assert normalize_diet(raw) == expected


def test_invalid_diet_raises() -> None:
    with pytest.raises(ValueError):
        normalize_diet("pescatarian")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Bangalore", "Bengaluru"),
        ("bombay", "Mumbai"),
        ("New Delhi", "Delhi"),
        ("madras", "Chennai"),
        ("Poona", "Pune"),
        ("hyd", "Hyderabad"),
        ("PUNE", "Pune"),
        ("  chennai ", "Chennai"),
    ],
)
def test_city_aliases(raw: str, expected: str) -> None:
    assert normalize_city(raw) == expected


def test_unknown_city_lists_valid_ones() -> None:
    with pytest.raises(ValueError) as exc:
        normalize_city("Atlantis")
    assert all(c in str(exc.value) for c in CITIES)

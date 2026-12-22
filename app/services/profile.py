"""Validate profile fields shared by signup and the profile page."""

import re
from dataclasses import dataclass

from app.services.allergens import normalize_allergens
from app.services.cities import normalize_city
from app.services.diet import normalize_diet

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class ProfileInput:
    name: str
    city: str
    address_text: str
    diet: str
    allergens: list[str]
    default_budget: int | None


def parse_profile(
    name: str, city: str, address_text: str, diet: str, allergens: list[str], budget: str
) -> ProfileInput:
    """Raise ValueError with a user-friendly message on bad input."""
    name = name.strip()
    if not name:
        raise ValueError("Name is required")
    address_text = address_text.strip()
    if not address_text:
        raise ValueError("Address is required")
    canonical, unknown = normalize_allergens(allergens)
    if unknown:
        raise ValueError("Unknown allergen: " + ", ".join(unknown))
    budget = budget.strip()
    default_budget: int | None = None
    if budget:
        if not budget.isdigit():
            raise ValueError("Budget must be a whole number of rupees")
        default_budget = int(budget)
    return ProfileInput(
        name=name,
        city=normalize_city(city),
        address_text=address_text,
        diet=normalize_diet(diet),
        allergens=canonical,
        default_budget=default_budget,
    )

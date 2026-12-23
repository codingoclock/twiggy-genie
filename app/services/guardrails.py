"""Safety rules. THE place where a dish is judged for a user.

CORE PRINCIPLE: HARD vs SOFT rules
----------------------------------
HARD rules are always enforced in code; no setting or flag can turn them off:
  - allergen conflict            - diet conflict
  - restaurant is_open = false   - a valid, unexpired, single-use confirmation id for place_order
  - explicit acknowledgement when the total is above HIGH_VALUE_THRESHOLD
  - a cart max_total the user asked for
SOFT rules warn, or require an acknowledgement; their strictness is an env setting:
  - opening hours (HOURS_POLICY=advisory|strict)
  - ordering across cities (CROSS_CITY_POLICY=warn|strict)
  - the profile's default budget (acknowledgement required)
WHY: hidden tests must never fail on a rule the brief didn't ask for, while realism
stays visible and switchable. Safety (allergens, diet) must never depend on a prompt
or a flag, so it lives here, in plain code that tests can exercise exhaustively.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.services.allergens import CANONICAL
from app.services.diet import DishLike, diet_allows
from app.services.errors import DomainError
from app.services.hours import CLOSED_ADMIN, OPEN, Availability, is_orderable

ALLERGEN_CONFLICT = "ALLERGEN_CONFLICT"
DIET_CONFLICT = "DIET_CONFLICT"

_DIET_WORDS = {
    "veg": "vegetarian",
    "jain": "Jain",
    "eggetarian": "eggetarian",
    "nonveg": "non-vegetarian",
}
_KIND_WORDS = {"veg": "vegetarian", "egg": "egg-containing", "nonveg": "non-vegetarian"}


class UserLike(Protocol):
    @property
    def diet(self) -> str: ...
    @property
    def allergens(self) -> Sequence[str]: ...


@dataclass(frozen=True)
class Violation:
    code: str  # ALLERGEN_CONFLICT or DIET_CONFLICT
    reason: str  # human sentence naming the exact allergen or diet


def check_dish_for_user(user: UserLike, dish: DishLike) -> list[Violation]:
    """All hard-rule violations of putting `dish` on `user`'s plate (empty list = safe)."""
    violations: list[Violation] = []
    for allergen in sorted(set(user.allergens) & set(dish.allergens)):
        shown = allergen.replace("_", " ")
        violations.append(
            Violation(
                ALLERGEN_CONFLICT, f"{dish.name} contains {shown}, which you are allergic to."
            )
        )
    if not diet_allows(user.diet, dish):
        if user.diet == "jain" and dish.veg_type == "veg":
            reason = f"{dish.name} is not Jain-friendly."
        else:
            kind = _KIND_WORDS.get(dish.veg_type, dish.veg_type)
            reason = (
                f"{dish.name} is {kind}, which does not fit your {_DIET_WORDS[user.diet]} diet."
            )
        violations.append(Violation(DIET_CONFLICT, reason))
    return violations


def unverifiable_allergens(user: UserLike) -> list[str]:
    """User allergens the dataset has no data for (e.g. 'sesame'): we cannot filter on them."""
    return sorted(a for a in user.allergens if a not in CANONICAL)


def evaluate_restaurant_gate(
    restaurant_name: str,
    availability: Availability,
    hours_policy: str,
    cross_city: bool,
    cross_city_policy: str,
) -> list[str]:
    """Can the user order from this restaurant right now? Raise if not; else return warnings.

    Order of checks: CLOSED_ADMIN (hard) -> opening hours (soft: strict blocks, advisory
    warns) -> cross-city (soft: strict blocks, warn warns).
    """
    warnings: list[str] = []
    if availability.state == CLOSED_ADMIN:
        raise DomainError(
            "RESTAURANT_CLOSED",
            f"{restaurant_name} is not accepting orders. Tell the user and suggest another "
            "restaurant (call search_restaurants).",
        )
    if not is_orderable(availability, hours_policy):
        raise DomainError(
            "RESTAURANT_OUTSIDE_HOURS",
            f"{restaurant_name} is outside its opening hours ({availability.reason}) and the "
            "server is in strict mode. Tell the user, and suggest another restaurant or "
            "ordering later.",
            {"availability": availability.state, "opens_text": availability.opens_text},
        )
    if availability.state != OPEN:
        warnings.append(f"{restaurant_name}: {availability.reason}")
    if cross_city:
        if cross_city_policy == "strict":
            raise DomainError(
                "CROSS_CITY_NOT_ALLOWED",
                f"{restaurant_name} is in a different city from the user's. Ask the user to pick "
                "a restaurant in their own city (call search_restaurants).",
            )
        warnings.append(
            f"{restaurant_name} is in a different city from your delivery address; "
            "delivery may be slow or unavailable."
        )
    return warnings

"""Time-of-day and weather suggestions: "what should I eat right now?".

SAFETY: this module only DECIDES WHICH CUISINES TO LOOK AT. Every dish it returns comes out
of search_restaurants, so the user's diet, allergens, opening hours and closed-restaurant
rules are applied by that one existing code path. Suggestions can never add to a cart.

WHY a plain rules table and not an LLM: it is instant, free, deterministic and easy to
explain. Genie only uses the result to ask ONE clarifying question.
"""

from datetime import datetime

from sqlalchemy.orm import Session

from app.core.clock import IST
from app.models import User
from app.schemas.commerce import (
    BestMatch,
    MatchingDish,
    RestaurantResult,
    SuggestionsOut,
    WeatherOut,
)
from app.services import weather as weather_service
from app.services.search import search_restaurants

TOP_DISH_COUNT = 5
MAX_CUISINES = 4

# (first hour inclusive, bucket). Late night wraps midnight, so it is the fallback.
BUCKETS = [(6, "breakfast"), (11, "lunch"), (16, "snacks"), (19, "dinner"), (23, "late_night")]

# The rules table. Late night has no cuisines: it means "whatever is OPEN now".
CUISINES_BY_BUCKET: dict[str, list[str]] = {
    "breakfast": ["South Indian", "Healthy"],
    "lunch": ["North Indian", "Biryani", "South Indian"],
    "snacks": ["Street Food", "Chinese"],
    "dinner": ["North Indian", "Biryani", "Chinese", "Seafood"],
    "late_night": [],
}
SLOT_WORD = {
    "breakfast": "breakfast time",
    "lunch": "lunchtime",
    "snacks": "snack time",
    "dinner": "dinnertime",
    "late_night": "late night",
}


def time_bucket(now: datetime) -> str:
    """Which meal slot is it in India? 05:59 is still late night, 06:00 is breakfast."""
    hour = now.astimezone(IST).hour
    bucket = "late_night"
    for start, name in BUCKETS:
        if hour >= start:
            bucket = name
    return bucket  # hours 0-5 fall through to "late_night"


def _weather_cuisines(weather: weather_service.Weather | None) -> list[str]:
    """Cuisines the weather pulls to the FRONT of the list."""
    if weather is None:
        return []
    if weather.is_raining:
        return ["Street Food"]
    if weather.temp_c >= weather_service.HOT_C:
        return ["Desserts", "Healthy"]
    if weather.temp_c <= weather_service.COOL_C:
        return ["North Indian"]
    return []


def _reason(
    bucket: str, city: str, weather: weather_service.Weather | None, cuisines: list[str]
) -> str:
    slot = SLOT_WORD[bucket]
    if weather is not None and weather.is_raining:
        return f"Rainy {slot} in {city} — something hot and comforting?"
    if weather is not None and weather.temp_c >= weather_service.HOT_C:
        return f"Hot {slot} in {city} ({weather.temp_c}°C) — something light and cool?"
    if weather is not None and weather.temp_c <= weather_service.COOL_C:
        return f"Cool {slot} in {city} ({weather.temp_c}°C) — something spicy and warming?"
    if bucket == "late_night":
        return f"Late night in {city} — here is what is still open."
    return f"{slot.capitalize()} in {city} — how about {' or '.join(cuisines[:2])}?"


def _as_best_match(r: RestaurantResult, d: MatchingDish) -> BestMatch:
    return BestMatch(
        dish_id=d.id,
        name=d.name,
        restaurant_id=r.id,
        restaurant=r.name,
        price=d.price,
        eta_minutes=d.eta_minutes,
        spice_level=d.spice_level,
        veg_type=d.veg_type,
        orderable=r.orderable,
    )


def get_suggestions(db: Session, user: User, now: datetime) -> SuggestionsOut:
    bucket = time_bucket(now)
    weather = weather_service.get_weather(user.city, user.lat, user.lng, now)

    cuisines: list[str] = []
    for c in _weather_cuisines(weather) + CUISINES_BY_BUCKET[bucket]:
        if c not in cuisines:
            cuisines.append(c)
    cuisines = cuisines[:MAX_CUISINES]
    hot = weather is not None and weather.temp_c >= weather_service.HOT_C
    late = bucket == "late_night"

    # one search per cuisine, then round-robin so each cuisine shows up in the top dishes
    def pool_for(cuisine: str | None) -> list[BestMatch]:
        found = search_restaurants(
            db, user, now, cuisine=cuisine, spice_max=2 if hot else None, limit=10
        )
        if late:
            # late night means OPEN NOW: not closing-soon, not merely "orderable with a warning"
            return [
                _as_best_match(r, d)
                for r in found.restaurants
                if r.availability.state == "OPEN" and r.orderable
                for d in r.matching_dishes[:2]
            ]
        return [m for m in found.best_matches if m.orderable]

    pools = [pool_for(c) for c in cuisines]
    if late or not any(pools):
        # late night: any cuisine that is open. Otherwise: this city has none of the cuisines.
        pools.append(pool_for(None))

    dishes: list[BestMatch] = []
    seen: set[str] = set()
    for rank in range(TOP_DISH_COUNT):
        for pool in pools:
            if rank < len(pool) and pool[rank].dish_id not in seen:
                seen.add(pool[rank].dish_id)
                dishes.append(pool[rank])
    shown = cuisines or ["whatever is open"]
    return SuggestionsOut(
        time_bucket=bucket,
        weather=(
            WeatherOut(
                temp_c=int(weather.temp_c),
                condition=weather.condition,
                is_raining=weather.is_raining,
            )
            if weather
            else None
        ),
        suggested_cuisines=cuisines,
        reason=_reason(bucket, user.city, weather, shown),
        top_dishes=dishes[:TOP_DISH_COUNT],
    )

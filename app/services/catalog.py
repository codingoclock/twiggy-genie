"""Helpers shared by search, cart and orders: availability loading, distance, wrapping."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Dish, Restaurant, RestaurantHours, RestaurantHoursOverride, User
from app.schemas.commerce import AvailabilityOut, UntrustedText
from app.services.eta import dish_eta
from app.services.geo import haversine_km, travel_minutes
from app.services.hours import Availability, HoursWindow, get_availability
from app.services.injection import scan_text


def untrusted(text: str) -> UntrustedText:
    """Clean and label restaurant-written text so consumers can't mistake it for instructions.

    WHY here: search and get_menu are the only places a description leaves the server, so
    scanning in this one function protects REST and MCP alike.
    """
    clean, flagged, _rules = scan_text(text)
    return UntrustedText(untrusted_text=clean, injection_flagged=flagged)


def availability_out(a: Availability) -> AvailabilityOut:
    return AvailabilityOut(
        state=a.state,
        reason=a.reason,
        opens_at=a.opens_at,
        opens_text=a.opens_text,
        closes_at=a.closes_at,
        minutes_to_close=a.minutes_to_close,
    )


def load_availability(
    db: Session, restaurants: Sequence[Restaurant], now: datetime
) -> dict[str, Availability]:
    """Availability for many restaurants with two queries (hours + overrides), not 2 per row."""
    if not restaurants:
        return {}
    ids = [r.id for r in restaurants]
    rows: dict[str, list[HoursWindow]] = defaultdict(list)
    for h in db.scalars(select(RestaurantHours).where(RestaurantHours.restaurant_id.in_(ids))):
        rows[h.restaurant_id].append(HoursWindow(h.day_of_week, h.open_minute, h.close_minute))
    overrides: dict[str, list[RestaurantHoursOverride]] = defaultdict(list)
    earliest = (now - timedelta(days=2)).date()
    for o in db.scalars(
        select(RestaurantHoursOverride).where(
            RestaurantHoursOverride.restaurant_id.in_(ids), RestaurantHoursOverride.date >= earliest
        )
    ):
        overrides[o.restaurant_id].append(o)
    buffer_min = get_settings().last_order_buffer_min
    return {
        r.id: get_availability(r, rows[r.id], overrides[r.id], now, buffer_min) for r in restaurants
    }


def travel_for(user: User, restaurant: Restaurant) -> tuple[float, int]:
    """(distance in km, ride minutes) from the restaurant to the user's saved location."""
    km = haversine_km(user.lat, user.lng, restaurant.lat, restaurant.lng)
    return km, travel_minutes(km)


def dish_eta_for(dish: Dish, travel_min: int) -> int:
    return dish_eta(dish.prep_minutes, travel_min)

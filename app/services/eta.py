"""Delivery time estimates. Pure functions (travel time is computed by geo.py)."""

import math
import statistics
from collections.abc import Sequence


def dish_eta(prep_minutes: int, travel_min: int) -> int:
    """One dish: kitchen time plus ride time."""
    return prep_minutes + travel_min


def restaurant_eta(prep_minutes_of_dishes: Sequence[int], travel_min: int) -> int:
    """A restaurant as a whole: the MEDIAN prep time of its dishes plus ride time.

    Median (not mean) so one very slow dish doesn't distort the headline number.
    """
    return math.ceil(statistics.median(prep_minutes_of_dishes)) + travel_min


def cart_eta(prep_minutes_in_cart: Sequence[int], travel_min: int) -> int:
    """A cart: the MAX prep time plus ride time.

    A kitchen cooks the items in parallel, so the order is ready when the slowest
    item is ready. Summing prep times would wildly overestimate.
    """
    return max(prep_minutes_in_cart) + travel_min

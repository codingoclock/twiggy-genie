"""Distance and travel time. Pure functions: no database, no clock."""

import math

from app.core.config import get_settings

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two points in kilometres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat, dlng = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def travel_minutes(
    km: float,
    speed_kmph: float | None = None,
    road_factor: float | None = None,
    handover_min: int | None = None,
) -> int:
    """Minutes for the rider to reach the customer.

    Straight-line km is multiplied by ROAD_FACTOR (roads are longer than the
    crow flies), divided by rider speed, rounded UP, plus a fixed handover time.
    Parameters default to settings; tests pass explicit values.
    """
    s = get_settings()
    speed = speed_kmph if speed_kmph is not None else s.eta_speed_kmph
    factor = road_factor if road_factor is not None else s.eta_road_factor
    handover = handover_min if handover_min is not None else s.eta_handover_min
    return math.ceil(km * factor / speed * 60) + handover

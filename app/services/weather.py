"""Current weather for a city, from Open-Meteo (free, no API key).

WHY it can never break an order: weather only SHAPES a suggestion. Any problem (timeout,
HTTP error, bad JSON, provider switched off) returns None and the caller carries on without
weather. Nothing here touches safety rules, carts or orders.

WHY an in-process cache (30 min per city) and not a database table: the data is public and
cheap to refetch, a miss costs one 3 s-capped call, and a table would need a Neon migration
for no gain. On serverless each warm instance fetches a city at most once per 30 minutes.

WHY `fixed` exists: evals and tests must be reproducible, and real weather changes daily.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx2

from app.core.config import get_settings

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

# WMO weather codes that mean water is falling: drizzle, rain, showers, thunderstorm.
RAIN_CODES = {*range(51, 58), *range(61, 68), *range(80, 83), *range(95, 100)}
HOT_C = 32
COOL_C = 18

_CONDITIONS = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle",
    57: "freezing drizzle", 61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain",
    67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "heavy showers", 85: "snow showers",
    86: "snow showers", 95: "thunderstorm", 96: "thunderstorm", 97: "thunderstorm",
    99: "thunderstorm",
}  # fmt: skip


@dataclass(frozen=True)
class Weather:
    temp_c: float
    condition: str
    is_raining: bool


# city -> (fetched_at, weather). Module state on purpose: it is a cache, not business data.
_cache: dict[str, tuple[datetime, Weather]] = {}


def clear_cache() -> None:
    """Tests call this so one test's weather never leaks into the next."""
    _cache.clear()


def parse_current(payload: dict) -> Weather | None:
    """Read Open-Meteo's `current` block. Returns None if the fields are not there."""
    try:
        current = payload["current"]
        temp = float(current["temperature_2m"])
        precipitation = float(current.get("precipitation") or 0)
        code = int(current["weather_code"])
    except (KeyError, TypeError, ValueError):
        return None
    return from_values(temp, precipitation, code)


def from_values(temp_c: float, precipitation: float, code: int) -> Weather:
    raining = precipitation > 0 or code in RAIN_CODES
    condition = _CONDITIONS.get(code, "unknown")
    if raining and code not in RAIN_CODES:
        condition = "light rain"  # precipitation measured although the code says dry
    return Weather(temp_c=round(temp_c), condition=condition, is_raining=raining)


def _fetch(lat: float, lng: float) -> Weather | None:
    settings = get_settings()
    params: dict[str, str | float] = {
        "latitude": lat,
        "longitude": lng,
        "current": "temperature_2m,precipitation,weather_code",
    }
    try:
        response = httpx2.get(OPEN_METEO_URL, params=params, timeout=settings.weather_timeout_s)
        response.raise_for_status()
        return parse_current(response.json())
    except (httpx2.HTTPError, ValueError):  # timeout, network, HTTP status, invalid JSON
        return None


def get_weather(city: str, lat: float, lng: float, now: datetime) -> Weather | None:
    """Weather for a city, or None. `now` is passed in so the cache is testable."""
    settings = get_settings()
    provider = settings.weather_provider
    if provider == "off":
        return None
    if provider == "fixed":
        code = settings.weather_fixed_code
        return from_values(settings.weather_fixed_temp_c, 1.0 if code in RAIN_CODES else 0, code)
    cached = _cache.get(city)
    if cached and now - cached[0] < timedelta(minutes=settings.weather_cache_minutes):
        return cached[1]
    fresh = _fetch(lat, lng)
    if fresh is not None:  # never cache a failure: the next request may succeed
        _cache[city] = (now, fresh)
    return fresh

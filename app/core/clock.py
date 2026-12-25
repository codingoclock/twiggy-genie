"""The ONE clock for the whole app.

WHY one clock: services take `now` as a parameter (so unit tests can pass any time), but
something has to supply it in production. Keeping that "something" in one function means
evals can freeze time in one place, and a reviewer can grep a single name.

`TWIGGY_FROZEN_NOW` (an ISO time with an offset, e.g. 2026-12-24T13:00:00+05:30) makes
now() return that instant forever. The evals use it so the same intent sees the same
opening hours, the same "is it lunch" answer and a status that does not drift. It is
refused when APP_ENV=production (see Settings), so a stray env var can never freeze a
live site.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.core.config import get_settings

IST = ZoneInfo("Asia/Kolkata")


def parse_frozen(value: str) -> datetime:
    """Parse the env value. Naive times are rejected: a clock without a zone is a bug."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("TWIGGY_FROZEN_NOW must include a UTC offset, e.g. +05:30")
    return parsed.astimezone(UTC)


def now() -> datetime:
    """Current time as an aware UTC datetime (or the frozen instant, outside production)."""
    frozen = get_settings().twiggy_frozen_now
    if frozen:
        return parse_frozen(frozen)
    return datetime.now(UTC)


def now_ist() -> datetime:
    """Same instant, shown in Asia/Kolkata (used for opening hours and display)."""
    return now().astimezone(IST)

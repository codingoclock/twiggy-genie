"""Parse a restaurant's raw 'HH:MM-HH:MM' string into per-day windows.

The first half parses the raw string into windows; the second half (get_availability)
decides whether a restaurant is open at a given instant.
day_of_week: 0 = Monday ... 6 = Sunday. Minutes are since midnight (0..1440).
Overnight windows (e.g. 18:00-02:00) are split into two rows so every row
satisfies open_minute < close_minute and a simple range query can use it.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

_PATTERN = re.compile(r"^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$")


@dataclass(frozen=True)
class HoursWindow:
    day_of_week: int
    open_minute: int
    close_minute: int


def _to_minutes(hour: str, minute: str, raw: str, allow_24: bool) -> int:
    h, m = int(hour), int(minute)
    if m > 59 or h > 24 or (h == 24 and (m != 0 or not allow_24)):
        raise ValueError(f"invalid time in open_hours: {raw!r}")
    return h * 60 + m


def parse_open_hours(raw: str) -> list[HoursWindow]:
    match = _PATTERN.match(raw.strip())
    if not match:
        raise ValueError(f"malformed open_hours: {raw!r}")
    open_m = _to_minutes(match[1], match[2], raw, allow_24=False)
    close_m = _to_minutes(match[3], match[4], raw, allow_24=True)

    if open_m == 0 and close_m == 0:  # "00:00-00:00" means open 24 hours
        return [HoursWindow(d, 0, 1440) for d in range(7)]
    if open_m == close_m:
        raise ValueError(f"open and close are equal: {raw!r}")
    if close_m == 0:  # e.g. 10:00-00:00 means until midnight, no spill-over
        close_m = 1440
    if open_m < close_m:  # normal same-day window
        return [HoursWindow(d, open_m, close_m) for d in range(7)]

    # Overnight: evening part on day d, after-midnight part on day d+1 (Sunday wraps to Monday).
    rows: list[HoursWindow] = []
    for d in range(7):
        rows.append(HoursWindow(d, open_m, 1440))
        rows.append(HoursWindow((d + 1) % 7, 0, close_m))
    return sorted(rows, key=lambda w: (w.day_of_week, w.open_minute))


# ---------------------------------------------------------------------------
# Availability: is this restaurant open at a given instant? (pure; `now` is passed in)
# ---------------------------------------------------------------------------

OPEN = "OPEN"
CLOSING_SOON = "CLOSING_SOON"
CLOSED_NOW = "CLOSED_NOW"
CLOSED_ADMIN = "CLOSED_ADMIN"

_DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class RestaurantLike(Protocol):
    @property
    def is_open(self) -> bool: ...
    @property
    def timezone(self) -> str: ...


class OverrideLike(Protocol):
    @property
    def date(self) -> date: ...
    @property
    def closed_all_day(self) -> bool: ...
    @property
    def open_minute(self) -> int | None: ...
    @property
    def close_minute(self) -> int | None: ...


@dataclass(frozen=True)
class Availability:
    """state is one of OPEN, CLOSING_SOON, CLOSED_NOW, CLOSED_ADMIN.

    opens_at / closes_at are local ISO timestamps (or None). opens_text is the
    same moment in words for people and LLMs ("today at 18:00").
    """

    state: str
    opens_at: str | None
    closes_at: str | None
    minutes_to_close: int | None
    reason: str
    opens_text: str | None = None


def _windows_for_day(
    day: date, rows: Sequence[HoursWindow], overrides: Sequence[OverrideLike]
) -> list[tuple[int, int]]:
    """Open windows (open_minute, close_minute) on one calendar day, after overrides.

    An override for that exact date REPLACES the normal weekly windows.
    """
    for o in overrides:
        if o.date == day:
            if o.closed_all_day or o.open_minute is None or o.close_minute is None:
                return []
            return [(o.open_minute, o.close_minute)]
    found = [(r.open_minute, r.close_minute) for r in rows if r.day_of_week == day.weekday()]
    return sorted(found)


def _human(offset_days: int, day: date, minute: int) -> str:
    clock = f"{minute // 60:02d}:{minute % 60:02d}"
    if offset_days == 0:
        return f"today at {clock}"
    if offset_days == 1:
        return f"tomorrow at {clock}"
    return f"on {_DAY_NAMES[day.weekday()]} at {clock}"


def get_availability(
    restaurant: RestaurantLike,
    hours_rows: Sequence[HoursWindow],
    overrides: Sequence[OverrideLike],
    now_utc: datetime,
    last_order_buffer_min: int,
) -> Availability:
    """Decide the restaurant's state at `now_utc`.

    Precedence: is_open=false (CLOSED_ADMIN) beats everything. Otherwise the time is
    converted to the RESTAURANT's timezone (never the server's) and compared with
    that day's windows: a minute m is inside a window if open <= m < close.

    Overnight example, hours 18:00-02:00 stored as Mon 18:00-24:00 + Tue 00:00-02:00:
    on Monday 23:30 we are inside the Monday window, which ends at 1440. Because the
    next day has a window starting at 00:00, the opening CONTINUES, so closes_at is
    Tuesday 02:00 (not midnight), and minutes_to_close is 150.
    """
    if not restaurant.is_open:
        return Availability(
            CLOSED_ADMIN, None, None, None, "This restaurant is not accepting orders right now."
        )
    if now_utc.tzinfo is None:
        raise ValueError("now_utc must be timezone-aware")
    local = now_utc.astimezone(ZoneInfo(restaurant.timezone)).replace(second=0, microsecond=0)
    today = local.date()
    minute = local.hour * 60 + local.minute

    for open_m, close_m in _windows_for_day(today, hours_rows, overrides):
        if open_m <= minute < close_m:
            # Follow the window across midnight while it keeps continuing from 00:00.
            end_minute, day = close_m, today
            always_open = False
            for step in range(7):
                if end_minute != 1440:
                    break
                day = day + timedelta(days=1)
                nxt = [w for w in _windows_for_day(day, hours_rows, overrides) if w[0] == 0]
                if not nxt:
                    break
                end_minute = nxt[0][1]
                if end_minute == 1440 and step == 6:
                    always_open = True  # a full week of continuous opening: open 24 hours
            if always_open:
                return Availability(OPEN, None, None, None, "Open 24 hours.")
            closes_local = datetime.combine(day, time(0, 0), tzinfo=local.tzinfo) + timedelta(
                minutes=end_minute
            )
            to_close = int((closes_local - local).total_seconds() // 60)
            state = CLOSING_SOON if to_close <= last_order_buffer_min else OPEN
            reason = (
                f"Open now, closes in {to_close} min." if state == CLOSING_SOON else "Open now."
            )
            return Availability(state, None, closes_local.isoformat(), to_close, reason)

    # Closed now: find the next opening within the next 7 days.
    for offset in range(8):
        day = today + timedelta(days=offset)
        for open_m, _close_m in _windows_for_day(day, hours_rows, overrides):
            if offset == 0 and open_m <= minute:
                continue
            opens_local = datetime.combine(day, time(0, 0), tzinfo=local.tzinfo) + timedelta(
                minutes=open_m
            )
            text = _human(offset, day, open_m)
            return Availability(
                CLOSED_NOW, opens_local.isoformat(), None, None, f"Closed now; opens {text}.", text
            )
    return Availability(CLOSED_NOW, None, None, None, "Closed now; no opening in the next 7 days.")


def is_orderable(availability: Availability, policy: str) -> bool:
    """Can an order be placed given the availability and HOURS_POLICY?

    CLOSED_ADMIN is a hard rule: never. 'strict' needs OPEN (so the last-order
    buffer applies). 'advisory' allows anything else; callers add a warning.
    """
    if policy not in ("advisory", "strict"):
        raise ValueError("HOURS_POLICY must be 'advisory' or 'strict'")
    if availability.state == CLOSED_ADMIN:
        return False
    if policy == "strict":
        return availability.state == OPEN
    return True

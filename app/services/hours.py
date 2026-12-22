"""Parse a restaurant's raw 'HH:MM-HH:MM' string into per-day windows.

This is parsing only; deciding whether a restaurant is open NOW is L2.
day_of_week: 0 = Monday ... 6 = Sunday. Minutes are since midnight (0..1440).
Overnight windows (e.g. 18:00-02:00) are split into two rows so every row
satisfies open_minute < close_minute and a simple range query can use it.
"""

import re
from dataclasses import dataclass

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

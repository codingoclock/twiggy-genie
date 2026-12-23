from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.services.hours import (
    CLOSED_ADMIN,
    CLOSED_NOW,
    CLOSING_SOON,
    OPEN,
    Availability,
    get_availability,
    is_orderable,
    parse_open_hours,
)

IST = ZoneInfo("Asia/Kolkata")
BUFFER = 15
RESTAURANT = SimpleNamespace(is_open=True, timezone="Asia/Kolkata")


def at(day: int, hour: int, minute: int) -> datetime:
    """A moment in India time in Dec 2026 (21 Dec is a Monday)."""
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


def avail(hours: str, now: datetime, overrides=(), restaurant=RESTAURANT) -> Availability:
    return get_availability(restaurant, parse_open_hours(hours), list(overrides), now, BUFFER)


@pytest.mark.parametrize(
    ("h", "m", "state"),
    [
        (9, 59, CLOSED_NOW),
        (10, 0, OPEN),
        (12, 0, OPEN),
        (22, 44, OPEN),
        (22, 45, CLOSING_SOON),
        (22, 59, CLOSING_SOON),
        (23, 0, CLOSED_NOW),
    ],
)
def test_normal_hours_boundaries(h: int, m: int, state: str) -> None:
    assert avail("10:00-23:00", at(21, h, m)).state == state


def test_normal_hours_details() -> None:
    before = avail("10:00-23:00", at(21, 9, 59))
    assert before.opens_text == "today at 10:00" and before.opens_at.startswith("2026-12-21T10:00")
    after = avail("10:00-23:00", at(21, 23, 0))
    assert after.opens_text == "tomorrow at 10:00"
    soon = avail("10:00-23:00", at(21, 22, 45))
    assert soon.minutes_to_close == 15 and soon.closes_at.startswith("2026-12-21T23:00")
    assert avail("10:00-23:00", at(21, 22, 44)).minutes_to_close == 16


@pytest.mark.parametrize(
    ("day", "h", "m", "state"),
    [
        (21, 17, 59, CLOSED_NOW),
        (21, 18, 0, OPEN),
        (21, 23, 59, OPEN),
        (22, 0, 0, OPEN),
        (22, 1, 44, OPEN),
        (22, 1, 45, CLOSING_SOON),
        (22, 2, 0, CLOSED_NOW),
    ],
)
def test_overnight_boundaries(day: int, h: int, m: int, state: str) -> None:
    assert avail("18:00-02:00", at(day, h, m)).state == state


def test_overnight_is_one_continuous_opening() -> None:
    late = avail("18:00-02:00", at(21, 23, 30))
    assert late.closes_at.startswith("2026-12-22T02:00")  # Tuesday 02:00, not midnight
    assert late.minutes_to_close == 150
    assert avail("18:00-02:00", at(21, 18, 0)).minutes_to_close == 480
    assert avail("18:00-02:00", at(22, 0, 0)).minutes_to_close == 120


def test_overnight_after_close_reopens_same_evening() -> None:
    a = avail("18:00-02:00", at(22, 2, 0))
    assert a.state == CLOSED_NOW and a.opens_text == "today at 18:00"


def test_sunday_wraps_to_monday() -> None:
    # 27 Dec 2026 is a Sunday.
    sunday_late = avail("18:00-02:00", at(27, 23, 0))
    assert sunday_late.state == OPEN and sunday_late.closes_at.startswith("2026-12-28T02:00")
    monday_early = avail("18:00-02:00", at(28, 1, 0))
    assert monday_early.state == OPEN and monday_early.minutes_to_close == 60


def test_24_hours() -> None:
    for h, m in [(0, 0), (3, 33), (23, 59)]:
        a = avail("00:00-00:00", at(21, h, m))
        assert a.state == OPEN and a.closes_at is None


def test_admin_closed_beats_everything() -> None:
    closed = SimpleNamespace(is_open=False, timezone="Asia/Kolkata")
    a = avail("10:00-23:00", at(21, 12, 0), restaurant=closed)
    assert a.state == CLOSED_ADMIN and a.opens_at is None


def test_override_closed_all_day() -> None:
    ov = SimpleNamespace(
        date=date(2026, 12, 21), closed_all_day=True, open_minute=None, close_minute=None
    )
    a = avail("10:00-23:00", at(21, 12, 0), [ov])
    assert a.state == CLOSED_NOW and a.opens_text == "tomorrow at 10:00"


def test_override_special_hours_replace_normal() -> None:
    ov = SimpleNamespace(
        date=date(2026, 12, 21), closed_all_day=False, open_minute=720, close_minute=840
    )
    assert avail("10:00-23:00", at(21, 11, 0), [ov]).state == CLOSED_NOW
    assert avail("10:00-23:00", at(21, 12, 30), [ov]).state == OPEN
    assert avail("10:00-23:00", at(21, 14, 0), [ov]).state == CLOSED_NOW
    assert avail("10:00-23:00", at(22, 11, 0), [ov]).state == OPEN  # other days unaffected


def test_uses_restaurant_timezone_not_server_time() -> None:
    instant = datetime(2026, 12, 21, 4, 30, tzinfo=UTC)  # 10:00 in India, 04:30 in UTC
    assert avail("10:00-23:00", instant).state == OPEN
    utc_rest = SimpleNamespace(is_open=True, timezone="UTC")
    assert avail("10:00-23:00", instant, restaurant=utc_rest).state == CLOSED_NOW


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError):
        avail("10:00-23:00", datetime(2026, 12, 21, 12, 0))


def test_next_opening_further_than_tomorrow() -> None:
    ov = [
        SimpleNamespace(
            date=date(2026, 12, 21) + timedelta(days=i),
            closed_all_day=True,
            open_minute=None,
            close_minute=None,
        )
        for i in range(0, 3)
    ]
    a = avail("10:00-23:00", at(21, 12, 0), ov)
    assert a.opens_text == "on Thursday at 10:00"  # 24 Dec 2026


@pytest.mark.parametrize(
    ("state", "policy", "expected"),
    [
        (OPEN, "advisory", True),
        (CLOSING_SOON, "advisory", True),
        (CLOSED_NOW, "advisory", True),
        (CLOSED_ADMIN, "advisory", False),
        (OPEN, "strict", True),
        (CLOSING_SOON, "strict", False),
        (CLOSED_NOW, "strict", False),
        (CLOSED_ADMIN, "strict", False),
    ],
)
def test_is_orderable_truth_table(state: str, policy: str, expected: bool) -> None:
    assert is_orderable(Availability(state, None, None, None, ""), policy) is expected


def test_is_orderable_rejects_unknown_policy() -> None:
    with pytest.raises(ValueError):
        is_orderable(Availability(OPEN, None, None, None, ""), "lenient")

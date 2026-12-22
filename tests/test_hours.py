import pytest

from app.services.hours import HoursWindow, parse_open_hours


def test_normal_window_gives_seven_rows() -> None:
    rows = parse_open_hours("10:00-23:00")
    assert rows == [HoursWindow(d, 600, 1380) for d in range(7)]


def test_overnight_window_gives_fourteen_rows() -> None:
    rows = parse_open_hours("18:00-02:00")
    assert len(rows) == 14
    assert HoursWindow(0, 1080, 1440) in rows  # Monday evening
    assert HoursWindow(1, 0, 120) in rows  # spills into Tuesday morning


def test_overnight_sunday_wraps_to_monday() -> None:
    rows = parse_open_hours("18:00-02:00")
    assert HoursWindow(6, 1080, 1440) in rows  # Sunday evening
    assert HoursWindow(0, 0, 120) in rows  # ...continues Monday 00:00-02:00


def test_every_row_satisfies_open_before_close() -> None:
    for raw in ("10:00-23:00", "18:00-02:00", "00:00-00:00", "10:00-00:00"):
        assert all(w.open_minute < w.close_minute for w in parse_open_hours(raw))


def test_24_hours() -> None:
    assert parse_open_hours("00:00-00:00") == [HoursWindow(d, 0, 1440) for d in range(7)]


def test_close_at_midnight_means_until_end_of_day() -> None:
    assert parse_open_hours("10:00-00:00") == [HoursWindow(d, 600, 1440) for d in range(7)]


@pytest.mark.parametrize(
    "bad",
    ["", "10-23", "25:00-26:00", "10:60-12:00", "abc", "10:00-10:00", "10:00–23:00", "24:00-02:00"],
)
def test_malformed_raises(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_open_hours(bad)

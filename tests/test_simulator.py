from datetime import UTC, datetime, timedelta

import pytest

from app.services.simulator import (
    ACCEPTED,
    CANCELLED,
    DELIVERED,
    OUT_FOR_DELIVERY,
    PLACED,
    PREPARING,
    eta_remaining_minutes,
    order_status,
)

T0 = datetime(2026, 12, 21, 6, 30, tzinfo=UTC)
ETA, PREP = 30, 12  # sim minutes: stages at 0, 1, 2, 14, 30


def status_at(seconds: float, speed: float, cancelled_at=None) -> str:
    return order_status(T0, ETA, PREP, cancelled_at, T0 + timedelta(seconds=seconds), speed)[0]


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, PLACED),
        (59, PLACED),
        (60, ACCEPTED),
        (119, ACCEPTED),
        (120, PREPARING),
        (839, PREPARING),
        (840, OUT_FOR_DELIVERY),
        (1799, OUT_FOR_DELIVERY),
        (1800, DELIVERED),
        (99999, DELIVERED),
    ],
)
def test_stage_boundaries_real_time(seconds: float, expected: str) -> None:
    assert status_at(seconds, 1) == expected


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [  # SIM_SPEED 6: every real second is 6 simulated seconds
        (9, PLACED),
        (10, ACCEPTED),
        (19, ACCEPTED),
        (20, PREPARING),
        (139, PREPARING),
        (140, OUT_FOR_DELIVERY),
        (299, OUT_FOR_DELIVERY),
        (300, DELIVERED),
    ],
)
def test_stage_boundaries_sim_speed_6(seconds: float, expected: str) -> None:
    assert status_at(seconds, 6) == expected


def test_cancelled_overrides_everything() -> None:
    assert status_at(99999, 6, cancelled_at=T0 + timedelta(seconds=5)) == CANCELLED
    assert status_at(0, 6, cancelled_at=T0) == CANCELLED


def test_timeline_has_real_world_timestamps() -> None:
    _, timeline = order_status(T0, ETA, PREP, None, T0, 6)
    assert [t["status"] for t in timeline] == [
        PLACED,
        ACCEPTED,
        PREPARING,
        OUT_FOR_DELIVERY,
        DELIVERED,
    ]
    assert timeline[0]["at"] == T0.isoformat()
    assert timeline[-1]["at"] == (T0 + timedelta(minutes=5)).isoformat()  # 30 sim min / 6


def test_timeline_includes_cancellation() -> None:
    _, timeline = order_status(T0, ETA, PREP, T0 + timedelta(seconds=3), T0, 6)
    assert timeline[-1]["status"] == CANCELLED


def test_slow_kitchen_never_exceeds_eta() -> None:
    # prep longer than eta (bad data): OUT_FOR_DELIVERY starts no later than DELIVERED.
    status, _ = order_status(T0, 10, 50, None, T0 + timedelta(minutes=9), 1)
    assert status == PREPARING


def test_eta_remaining() -> None:
    assert eta_remaining_minutes(T0, 30, T0, 6) == 30
    assert eta_remaining_minutes(T0, 30, T0 + timedelta(minutes=2), 6) == 18
    assert eta_remaining_minutes(T0, 30, T0 + timedelta(hours=2), 6) == 0


def test_no_negative_elapsed_before_placement() -> None:
    assert status_at(-30, 6) == PLACED

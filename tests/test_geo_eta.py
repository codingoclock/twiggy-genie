import pytest

from app.services.eta import cart_eta, dish_eta, restaurant_eta
from app.services.geo import haversine_km, travel_minutes


def test_haversine_known_distance() -> None:
    # Bengaluru centre to Mumbai centre is roughly 845 km.
    assert 835 < haversine_km(12.97, 77.59, 19.06, 72.88) < 860
    assert haversine_km(12.97, 77.59, 12.97, 77.59) == 0


def test_travel_minutes_formula() -> None:
    # 10 km * 1.3 / 30 km/h * 60 = 26 min, +3 handover
    assert travel_minutes(10, speed_kmph=30, road_factor=1.3, handover_min=3) == 29
    # rounds UP: 1 km -> 2.6 -> 3, +3
    assert travel_minutes(1, 30, 1.3, 3) == 6
    assert travel_minutes(0, 30, 1.3, 3) == 3


def test_travel_minutes_uses_settings_defaults() -> None:
    assert travel_minutes(10) == 29  # conftest pins 30 km/h, 1.3, 3 min


def test_eta_models() -> None:
    assert dish_eta(12, 10) == 22
    assert restaurant_eta([10, 20, 30], 10) == 30  # median 20 + 10
    assert restaurant_eta([10, 20], 5) == 20  # median 15 + 5
    assert cart_eta([10, 25, 12], 10) == 35  # MAX prep (parallel kitchen) + travel, not the sum


def test_cart_eta_is_not_the_sum() -> None:
    assert cart_eta([20, 20, 20], 10) == 30


@pytest.mark.parametrize("km", [0.5, 5, 12])
def test_travel_grows_with_distance(km: float) -> None:
    assert travel_minutes(km + 1) >= travel_minutes(km)

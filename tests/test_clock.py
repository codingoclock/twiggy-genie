"""The app-wide clock and its production guard (L5 Step 2)."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.core import clock
from app.core.config import Settings, get_settings

FROZEN = "2026-12-24T13:00:00+05:30"


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TWIGGY_FROZEN_NOW", FROZEN)
    monkeypatch.setenv("APP_ENV", "development")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_now_is_real_time_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TWIGGY_FROZEN_NOW", raising=False)
    get_settings.cache_clear()
    delta = abs((datetime.now(UTC) - clock.now()).total_seconds())
    assert delta < 5
    get_settings.cache_clear()


def test_frozen_now_returns_the_same_instant_every_time(frozen) -> None:
    first, second = clock.now(), clock.now()
    assert first == second == datetime(2026, 12, 24, 7, 30, tzinfo=UTC)
    assert clock.now_ist().hour == 13  # lunch time in India


def test_the_mcp_runtime_clock_follows_the_app_clock(frozen) -> None:
    from app.mcp import runtime

    assert runtime.now() == clock.now()


def test_frozen_clock_is_refused_in_production() -> None:
    with pytest.raises(ValidationError, match="not allowed when APP_ENV=production"):
        Settings(app_env="production", twiggy_frozen_now=FROZEN, _env_file=None)


def test_frozen_clock_is_fine_outside_production() -> None:
    assert Settings(app_env="development", twiggy_frozen_now=FROZEN, _env_file=None)


def test_a_naive_frozen_time_is_rejected() -> None:
    with pytest.raises(ValueError, match="UTC offset"):
        clock.parse_frozen("2026-12-24T13:00:00")


def test_a_typo_in_the_frozen_time_stops_startup() -> None:
    with pytest.raises(ValidationError):
        Settings(app_env="development", twiggy_frozen_now="lunch", _env_file=None)

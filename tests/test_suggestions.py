"""L7: time-of-day + weather suggestions. They only choose WHERE TO LOOK; safety is the search's."""

from datetime import UTC, datetime

import httpx2
import pytest

from app.core.clock import IST
from app.core.config import get_settings
from app.services import suggestions as sg
from app.services import weather
from tests.agent_helpers import Reply, make_chat, names
from tests.conftest import FROZEN_NOW as LUNCH  # 12:00 IST
from tests.helpers import make_user


@pytest.fixture(autouse=True)
def _fresh_weather_cache() -> None:
    weather.clear_cache()


def ist(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 21, hour, minute, tzinfo=IST)


# ------------------------------------------------------------------ time buckets
@pytest.mark.parametrize(
    ("hour", "minute", "bucket"),
    [
        (5, 59, "late_night"), (6, 0, "breakfast"), (10, 59, "breakfast"), (11, 0, "lunch"),
        (15, 59, "lunch"), (16, 0, "snacks"), (18, 59, "snacks"), (19, 0, "dinner"),
        (22, 59, "dinner"), (23, 0, "late_night"), (0, 0, "late_night"), (3, 30, "late_night"),
    ],
)  # fmt: skip
def test_time_bucket_boundaries(hour: int, minute: int, bucket: str) -> None:
    assert sg.time_bucket(ist(hour, minute)) == bucket


def test_bucket_uses_india_time_even_for_a_utc_instant() -> None:
    assert sg.time_bucket(datetime(2026, 12, 21, 0, 29, tzinfo=UTC)) == "late_night"  # 05:59 IST
    assert sg.time_bucket(datetime(2026, 12, 21, 0, 30, tzinfo=UTC)) == "breakfast"  # 06:00 IST


# ------------------------------------------------------------------ weather parsing
def test_parse_open_meteo_payload_and_rain_codes() -> None:
    w = weather.parse_current(
        {"current": {"temperature_2m": 23.6, "precipitation": 0.0, "weather_code": 63}}
    )
    assert w == weather.Weather(temp_c=24, condition="rain", is_raining=True)
    for code in (51, 57, 61, 67, 80, 82, 95, 99):
        assert weather.from_values(25, 0, code).is_raining, code
    for code in (0, 1, 2, 3, 45, 71, 85):
        assert not weather.from_values(25, 0, code).is_raining, code
    assert weather.from_values(25, 0.4, 0).is_raining  # measured rain beats a dry code
    assert weather.parse_current({"current": {"temperature_2m": 20}}) is None
    assert weather.parse_current({}) is None


# ------------------------------------------------------------------ fail soft + cache
def _use_open_meteo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "weather_provider", "open_meteo")


def test_timeout_http_error_and_bad_json_all_give_no_weather(monkeypatch) -> None:
    _use_open_meteo(monkeypatch)

    def timeout(*a, **k):
        raise httpx2.ConnectTimeout("slow")

    monkeypatch.setattr(httpx2, "get", timeout)
    assert weather.get_weather("Delhi", 28.6, 77.2, LUNCH) is None

    def bad_status(*a, **k):
        return httpx2.Response(500, request=httpx2.Request("GET", weather.OPEN_METEO_URL))

    monkeypatch.setattr(httpx2, "get", bad_status)
    assert weather.get_weather("Delhi", 28.6, 77.2, LUNCH) is None

    def bad_json(*a, **k):
        return httpx2.Response(200, text="not json", request=httpx2.Request("GET", "http://x"))

    monkeypatch.setattr(httpx2, "get", bad_json)
    assert weather.get_weather("Delhi", 28.6, 77.2, LUNCH) is None


def test_cache_hit_within_30_minutes_and_miss_after(monkeypatch) -> None:
    _use_open_meteo(monkeypatch)
    calls = []

    def fake_get(url, params, timeout):
        calls.append(params)
        body = {"current": {"temperature_2m": 30, "precipitation": 0, "weather_code": 1}}
        return httpx2.Response(200, json=body, request=httpx2.Request("GET", url))

    monkeypatch.setattr(httpx2, "get", fake_get)
    first = weather.get_weather("Pune", 18.5, 73.8, ist(12))
    again = weather.get_weather("Pune", 18.5, 73.8, ist(12, 29))
    assert first == again and len(calls) == 1  # hit
    weather.get_weather("Pune", 18.5, 73.8, ist(12, 31))
    assert len(calls) == 2  # miss: older than 30 minutes
    weather.get_weather("Delhi", 28.6, 77.2, ist(12, 31))
    assert len(calls) == 3  # the cache is per city
    assert calls[0]["current"] == "temperature_2m,precipitation,weather_code"


def test_a_failure_is_not_cached(monkeypatch) -> None:
    _use_open_meteo(monkeypatch)
    state = {"fail": True}

    def flaky(url, params, timeout):
        if state["fail"]:
            raise httpx2.ReadTimeout("slow")
        body = {"current": {"temperature_2m": 20, "precipitation": 0, "weather_code": 0}}
        return httpx2.Response(200, json=body, request=httpx2.Request("GET", url))

    monkeypatch.setattr(httpx2, "get", flaky)
    assert weather.get_weather("Pune", 18.5, 73.8, LUNCH) is None
    state["fail"] = False
    assert weather.get_weather("Pune", 18.5, 73.8, LUNCH) is not None


def test_provider_off_never_calls_the_network(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "weather_provider", "off")

    def boom(*a, **k):
        raise AssertionError("network used")

    monkeypatch.setattr(httpx2, "get", boom)
    assert weather.get_weather("Pune", 18.5, 73.8, LUNCH) is None


# ------------------------------------------------------------------ the suggestions themselves
def test_rainy_lunch_reason_and_cuisines(db) -> None:
    out = sg.get_suggestions(db, make_user(db), LUNCH)
    assert out.time_bucket == "lunch"
    assert out.weather is not None and out.weather.is_raining
    assert out.suggested_cuisines[0] == "Street Food"  # rain pulls it to the front
    assert out.reason == "Rainy lunchtime in Bengaluru — something hot and comforting?"
    assert 1 <= len(out.top_dishes) <= sg.TOP_DISH_COUNT


def test_no_weather_still_gives_suggestions(db, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "weather_provider", "off")
    out = sg.get_suggestions(db, make_user(db), LUNCH)
    assert out.weather is None
    assert out.suggested_cuisines == ["North Indian", "Biryani", "South Indian"]
    assert out.reason.startswith("Lunchtime in Bengaluru")
    assert out.top_dishes


def test_hot_weather_pulls_desserts_and_keeps_spice_light(db, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "weather_fixed_temp_c", 35)
    monkeypatch.setattr(get_settings(), "weather_fixed_code", 0)
    out = sg.get_suggestions(db, make_user(db), LUNCH)
    assert out.suggested_cuisines[:2] == ["Desserts", "Healthy"]
    assert all(d.spice_level <= 2 for d in out.top_dishes)
    assert out.reason.startswith("Hot lunchtime in Bengaluru (35°C)")


def test_cool_weather_pulls_north_indian_first(db, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "weather_fixed_temp_c", 15)
    monkeypatch.setattr(get_settings(), "weather_fixed_code", 3)
    out = sg.get_suggestions(db, make_user(db), ist(20))
    assert out.suggested_cuisines[0] == "North Indian" and out.time_bucket == "dinner"
    assert "spicy and warming" in out.reason


@pytest.mark.parametrize(
    ("diet", "allergens"),
    [
        ("veg", []),
        ("veg", ["dairy"]),
        ("jain", []),
        ("eggetarian", ["gluten"]),
        ("nonveg", ["shellfish"]),
    ],
)
def test_top_dishes_are_always_safe_and_orderable(db, diet, allergens) -> None:
    from sqlalchemy import select

    from app.models import Dish

    user = make_user(db, diet=diet, allergens=allergens)
    for when in (ist(8), ist(12), ist(17), ist(21), ist(23, 30)):
        out = sg.get_suggestions(db, user, when)
        for top in out.top_dishes:
            dish = db.scalar(select(Dish).where(Dish.id == top.dish_id))
            assert dish is not None and top.orderable
            assert not set(dish.allergens) & set(allergens), (top.name, when)
            if diet == "veg":
                assert dish.veg_type == "veg"
            if diet == "jain":
                assert dish.jain_friendly
            if diet == "eggetarian":
                assert dish.veg_type in ("veg", "egg")


def test_late_night_only_offers_restaurants_that_are_open_now(db) -> None:
    from app.services.hours import OPEN

    at = datetime(2026, 12, 21, 21, 0, tzinfo=UTC)  # 02:30 IST: Night Owl closed at 02:00
    out = sg.get_suggestions(db, make_user(db), at)
    assert out.time_bucket == "late_night"
    assert out.top_dishes, "the 24-hour restaurant is open"
    assert {d.restaurant_id for d in out.top_dishes} == {"R007"}
    # and at 01:00 IST Night Owl (18:00-02:00) is open too
    one_am = datetime(2026, 12, 20, 19, 30, tzinfo=UTC)
    open_ids = {
        d.restaurant_id
        for d in sg.get_suggestions(db, make_user(db, email="b@x.com"), one_am).top_dishes
    }
    assert "R003" in open_ids and "R004" not in open_ids  # R004 is closed by the admin flag
    assert OPEN == "OPEN"


def test_suggestions_never_change_the_cart(db, agent_env) -> None:
    from app.services import cart as cart_service

    user = make_user(db)
    sg.get_suggestions(db, user, LUNCH)
    assert cart_service.get_cart(db, user, LUNCH).items == []


# ------------------------------------------------------------------ REST + Genie flow
def test_rest_endpoint_returns_the_same_shape(logged_in) -> None:
    body = logged_in.get("/api/suggestions").json()
    assert set(body) == {"time_bucket", "weather", "suggested_cuisines", "reason", "top_dishes"}
    assert body["weather"]["is_raining"] is True


def test_rest_endpoint_needs_login(db_client) -> None:
    assert db_client.get("/api/suggestions").status_code in (401, 403)


def test_vague_request_calls_get_suggestions_then_asks_one_question(db, agent_env) -> None:
    def script(messages, step):
        if step == 0:
            return Reply(calls=[("get_suggestions", {})])
        return Reply("Rainy lunchtime! Street Food (hot chaat) or South Indian (dosa)?")

    user = make_user(db)
    chat = make_chat(db, user, script)
    events = chat.say("something nice")
    assert [e["name"] for e in names(events, "tool_call")] == ["get_suggestions"]
    assert chat.state.get("stage") in (None, "idle", "")  # no preview, nothing pending
    from app.services import cart as cart_service

    assert cart_service.get_cart(db, user, LUNCH).items == []

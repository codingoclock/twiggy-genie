"""G3: the order-tracking SSE stream. The loop takes its clock, sleep and reader as
parameters, so a frozen clock steps through every stage without waiting."""

import asyncio
import json
from datetime import timedelta

from sqlalchemy import select

from app.api import tracking
from app.api.tracking import track_stream
from app.models import Order, User
from app.services.cart import add_to_cart
from app.services.orders import cancel_order, place_order, preview_order, track_order
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_token, make_user, signup


def place_one(db, user, dish="D0001"):
    add_to_cart(db, user, NOW, dish, replace_cart=True)
    p = preview_order(db, user, NOW)
    return place_order(db, user, NOW, p.confirmation_id)


class StepClock:
    """A fake clock: `sleep` moves it forward, `monotonic` reads how far it moved."""

    def __init__(self) -> None:
        self.t = NOW

    def now(self):
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)

    def monotonic(self) -> float:
        return (self.t - NOW).total_seconds()


def run_stream(db, user, order_id, clk, last_event_id=None, poll=2, max_s=600, ping=10):
    def read():
        return track_order(db, user, clk.now(), order_id)

    async def collect():
        out = []
        async for chunk in track_stream(
            read, last_event_id=last_event_id, poll_s=poll, max_s=max_s, ping_s=ping,
            now=clk.now, sleep=clk.sleep, monotonic=clk.monotonic,
        ):  # fmt: skip
            out.append(chunk)
        return out

    return asyncio.run(collect())


def parse(chunks):
    """[(event name, data dict, id)] for the real events (comments and retry skipped)."""
    events = []
    for chunk in chunks:
        if chunk.startswith((":", "retry")):
            continue
        fields = dict(line.split(": ", 1) for line in chunk.strip().split("\n"))
        events.append((fields["event"], json.loads(fields["data"]), fields.get("id")))
    return events


def test_emits_each_stage_once_and_only_on_change_then_done(db) -> None:
    user = make_user(db)
    order = place_one(db, user)
    events = parse(run_stream(db, user, order.order_id, StepClock()))
    statuses = [d["status"] for n, d, _ in events if n == "status"]
    seen = list(dict.fromkeys(statuses))
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    ids = [i for n, _, i in events if n == "status"]
    assert len(ids) == len(set(ids))  # never the same (stage, eta) twice
    assert events[-1][0] == "done" and events[-1][1] == {"status": "DELIVERED"}
    polls_for_the_whole_order = 30 * 60 / 2  # far more polls than events: change-only
    assert len(events) < polls_for_the_whole_order / 10


def test_each_status_event_carries_eta_timeline_and_time(db) -> None:
    user = make_user(db)
    order = place_one(db, user)
    first = parse(run_stream(db, user, order.order_id, StepClock(), max_s=1))[0]
    name, data, event_id = first
    assert name == "status" and data["status"] == "PLACED"
    assert data["eta_minutes_remaining"] > 0 and len(data["timeline"]) == 5
    assert data["at"] == NOW.isoformat() and event_id.startswith("PLACED:")


def test_cancelled_order_ends_the_stream_with_done(db) -> None:
    user = make_user(db)
    order = place_one(db, user)
    cancel_order(db, user, NOW + timedelta(seconds=5), order.order_id)
    events = parse(run_stream(db, user, order.order_id, StepClock()))
    assert [e[0] for e in events] == ["status", "done"]
    assert events[0][1]["status"] == "CANCELLED" and events[0][1]["eta_minutes_remaining"] == 0
    assert events[1][1] == {"status": "CANCELLED"}


def test_a_stream_ends_after_its_lifetime_with_a_reconnect_event(db) -> None:
    user = make_user(db)
    order = place_one(db, user)
    events = parse(run_stream(db, user, order.order_id, StepClock(), max_s=30))
    assert events[-1][0] == "reconnect"
    assert all(e[0] != "done" for e in events)


def test_last_event_id_resumes_without_repeating(db) -> None:
    user = make_user(db)
    order = place_one(db, user)
    clk = StepClock()
    first = parse(run_stream(db, user, order.order_id, clk, max_s=30))
    last_id = [i for n, _, i in first if n == "status"][-1]
    # the browser reconnects at the same moment, sending Last-Event-ID
    second = parse(run_stream(db, user, order.order_id, clk, last_event_id=last_id, max_s=30))
    assert second[0][2] != last_id  # the first thing it hears is NEW
    old = {i for n, _, i in first if n == "status"}
    assert not ({i for n, _, i in second if n == "status"} & old)


def test_resuming_at_a_final_state_sends_only_done(db) -> None:
    user = make_user(db)
    order = place_one(db, user)
    clk = StepClock()
    clk.t = NOW + timedelta(hours=2)
    final_id = [i for n, _, i in parse(run_stream(db, user, order.order_id, clk)) if i][-1]
    events = parse(run_stream(db, user, order.order_id, clk, last_event_id=final_id))
    assert [e[0] for e in events] == ["done"]


def test_a_ping_comment_keeps_a_quiet_stream_alive(db) -> None:
    user = make_user(db)
    order = place_one(db, user)
    chunks = run_stream(db, user, order.order_id, StepClock(), max_s=60, ping=4)
    assert ": ping\n\n" in chunks and chunks[0] == "retry: 1000\n\n"


# ------------------------------------------------------------------ the endpoint
def logged_in_order(db_client, db, clock):
    signup(db_client)
    user = db.scalars(select(User)).one()
    return user, place_one(db, user)


def patch_tracking(monkeypatch, engine, clock):
    from sqlalchemy.orm import sessionmaker

    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(tracking, "get_sessionmaker", lambda: factory)
    monkeypatch.setattr(tracking.clock, "now", lambda: clock.now)


def test_the_endpoint_streams_a_delivered_order_and_closes(
    db_client, db, clock, engine, monkeypatch
) -> None:
    patch_tracking(monkeypatch, engine, clock)
    user, order = logged_in_order(db_client, db, clock)
    clock.now = NOW + timedelta(hours=2)
    with db_client.stream("GET", f"/api/orders/{order.order_id}/events") as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        assert "no-cache" in r.headers["cache-control"]
        body = "".join(r.iter_text())
    chunks = [c + "\n\n" for c in body.split("\n\n") if c]
    assert [n for n, _, _ in parse(chunks)] == ["status", "done"]


def test_another_users_order_is_404_and_anonymous_is_401(db_client, db, clock) -> None:
    owner = make_user(db, "owner@example.com")
    order = place_one(db, owner)
    signup(db_client)  # a different, logged-in user
    r = db_client.get(f"/api/orders/{order.order_id}/events")
    assert r.status_code == 404 and r.json()["error"]["code"] == "ORDER_NOT_FOUND"
    db_client.cookies.clear()
    assert db_client.get(f"/api/orders/{order.order_id}/events").status_code == 401


def test_a_bearer_client_can_follow_its_own_order_too(
    db_client, db, clock, engine, monkeypatch
) -> None:
    patch_tracking(monkeypatch, engine, clock)
    user = make_user(db)
    order = place_one(db, user)
    clock.now = NOW + timedelta(hours=2)
    headers = {"Authorization": f"Bearer {make_token(db, user)}"}
    with db_client.stream("GET", f"/api/orders/{order.order_id}/events", headers=headers) as r:
        assert r.status_code == 200 and "event: done" in "".join(r.iter_text())


# ---------------------------------------------------------------- cancel from the card
def test_cancel_from_the_card_needs_the_right_origin_and_a_cancellable_order(
    db_client, db, clock
) -> None:
    user, order = logged_in_order(db_client, db, clock)
    url = f"/api/orders/{order.order_id}/cancel"
    evil = db_client.post(url, headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403  # cookie-authenticated: Origin is checked
    db.expire_all()
    assert db.scalars(select(Order)).one().cancelled_at is None
    ok = db_client.post(url)  # the client sends the good Origin by default
    assert ok.status_code == 200 and ok.json()["status"] == "CANCELLED"


def test_cancel_is_refused_once_the_rider_has_the_order(db_client, db, clock) -> None:
    user, order = logged_in_order(db_client, db, clock)
    clock.now = NOW + timedelta(minutes=2)  # 12 simulated minutes: OUT_FOR_DELIVERY
    r = db_client.post(f"/api/orders/{order.order_id}/cancel")
    assert r.status_code == 409 and r.json()["error"]["code"] == "CANCEL_NOT_ALLOWED"


def test_a_bearer_cancel_needs_no_origin(db_client, db, clock) -> None:
    user = make_user(db)
    order = place_one(db, user)
    headers = {"Authorization": f"Bearer {make_token(db, user)}"}
    bare = db_client.post(f"/api/orders/{order.order_id}/cancel", headers={**headers, "Origin": ""})
    assert bare.status_code == 200

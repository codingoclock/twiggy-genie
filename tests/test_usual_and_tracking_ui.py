"""G2 + G3 in the chat: the boot data the page gets, the 'usual' prompt line and flow, and the
`order` event that opens the tracking card."""

import json
import re
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from app.agent import prompts
from app.mcp import runtime
from app.models import Order, User
from app.services.preferences import get_usual
from tests.agent_helpers import Reply, make_chat, names
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user, signup
from tests.test_agent_flows import orders, place, preview, say, scripted
from tests.test_preferences import order_once
from tests.test_tracking import place_one


def boot_of(client) -> dict:
    page = client.get("/chat")
    raw = re.search(r'id="boot">(.*?)</script>', page.text, re.S).group(1)
    return json.loads(raw)


def test_a_new_user_gets_no_chip_no_recent_orders_no_tracking(db_client) -> None:
    signup(db_client)
    boot = boot_of(db_client)
    assert boot["usual"] is None and boot["recent_orders"] == [] and boot["active_order"] is None


def test_the_usual_and_recent_orders_reach_the_page(db_client, db, clock, monkeypatch) -> None:
    monkeypatch.setattr(runtime, "now", lambda: clock.now)  # the chat page reads this clock
    signup(db_client)
    user = db.scalars(select(User)).one()
    place_one(db, user)  # placed at NOW; the clock is still NOW: it is in progress
    boot = boot_of(db_client)
    assert boot["usual"] == {"restaurant": "Test Cafe", "restaurant_id": "R001"}
    assert len(boot["recent_orders"]) == 1 and boot["recent_orders"][0]["status"] == "PLACED"
    assert boot["active_order"]["order_id"] == boot["recent_orders"][0]["order_id"]
    clock.now = NOW + timedelta(hours=2)  # delivered: nothing to track any more
    later = boot_of(db_client)
    assert later["active_order"] is None and later["recent_orders"][0]["status"] == "DELIVERED"


def test_only_the_last_three_orders_are_listed(db_client, db) -> None:
    signup(db_client)
    user = db.scalars(select(User)).one()
    for days in (5, 4, 3, 2):
        order_once(db, user, ["D0001"], days_ago=days)
    assert len(boot_of(db_client)["recent_orders"]) == 3


def test_the_page_script_wires_the_chip_the_reorder_button_and_the_stream() -> None:
    source = Path("app/web/static/chat.js").read_text()
    assert "if (boot.usual)" in source and 'send("Order my usual")' in source
    assert "Repeat my order ${o.order_id}" in source
    assert "new EventSource(" in source and "/cancel" in source and "es.close()" in source
    assert "innerHTML" not in source


# ------------------------------------------------------------------ Genie
def test_the_prompt_has_one_usual_line_with_ids_when_a_usual_exists(db) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001", "D0007"], days_ago=3, qty=2)
    usual = get_usual(db, user, NOW)
    system = prompts.build_system({"diet": "veg"}, {}, {}, usual)
    line = [x for x in system.split("\n") if x.startswith("USUAL:")]
    assert len(line) == 1
    assert "Test Cafe (R001)" in line[0] and "Plain Dosa (D0001) ×2" in line[0]
    assert "ordered 1 times" in line[0] and "last order 18 Dec" in line[0]
    assert "USUAL:" not in prompts.build_system({"diet": "veg"}, {}, {}, None)


def test_my_usual_goes_reorder_then_preview_then_yes_then_placed(db, agent_env) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001"], days_ago=3, qty=2)
    chat = make_chat(
        db, user,
        scripted(
            [lambda _: Reply(calls=[("reorder", {})]), preview, say("Place the usual?")],
            [place(), say("Placed.")],
        ),
    )  # fmt: skip
    first = chat.say("my usual")
    assert "USUAL: Test Cafe (R001)" in chat.chain.calls[0][0]["content"]
    assert [r["ok"] for r in names(first, "tool_result")] == [True, True]
    assert orders(db) == 1  # reorder and preview place nothing
    second = chat.say("yes")
    assert orders(db) == 2
    event = names(second, "order")[0]  # this opens the tracking card in the browser
    assert event["restaurant"] == "Test Cafe" and event["status"] == "PLACED"
    assert event["items"] == [{"name": "Plain Dosa", "qty": 2}] and event["total"] == 265
    newest = db.scalars(select(Order).order_by(Order.placed_at.desc())).first()
    assert event["order_id"] == newest.id

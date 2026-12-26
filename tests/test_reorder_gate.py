"""L8.1: `reorder` runs only when the user asked to repeat something.

Found by the live genie_smoke: on an account WITH past orders, "make it two" with an empty cart
made the model call `reorder` on the last order. Official intents I11/I18/I25 expect ONE
clarifying question and no cart change.
"""

import pytest
from sqlalchemy import select

from app.agent import policy, prompts
from app.models import AuditEvent
from app.services.cart import get_cart
from tests.agent_helpers import Reply, make_chat, names
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user
from tests.test_agent_flows import orders, say, scripted
from tests.test_preferences import order_once


@pytest.mark.parametrize(
    "text",
    [
        "my usual", "Order my usual", "the usual please", "usual from Test Cafe",
        "same as last time", "same as before", "same order again", "same thing as last time",
        "repeat my last order", "repeat the order", "repeat order ord_abc123", "reorder",
        "re-order that", "order that again", "as last time", "wahi purana", "wahi order dobara",
        "pehle jaisa", "pichli baar jaisa", "phir se wahi",
    ],
)  # fmt: skip
def test_repeat_requests_are_recognised(text: str) -> None:
    assert policy.is_reorder_request(text), text


@pytest.mark.parametrize(
    "text",
    [
        "make it two", "make it 2", "two please", "add one more", "something spicy under 300",
        "a veg biryani", "yes", "no", "can you repeat that?", "say it again", "order a pizza",
        "what is cheapest", "kuch teekha chahiye", "haan kar do", "cancel my order",
        "track my order", "something nice",
    ],
)  # fmt: skip
def test_other_messages_are_not_repeat_requests(text: str) -> None:
    assert not policy.is_reorder_request(text), text


def test_make_it_two_on_an_empty_cart_never_reorders(db, agent_env) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001"], days_ago=3, qty=2)  # a past order exists
    chat = make_chat(
        db, user,
        scripted(
            [lambda _: Reply(calls=[("reorder", {})]), say("What would you like two of?")],
        ),
    )  # fmt: skip
    events = chat.say("make it two")
    result = names(events, "tool_result")[0]
    assert result["ok"] is False and result["error_code"] == "NOT_REQUESTED"
    assert get_cart(db, user, NOW).items == []  # the cart did not change
    assert orders(db) == 1  # and nothing was placed
    kinds = [e.type for e in db.scalars(select(AuditEvent)) if e.type.startswith("genie_reorder")]
    assert kinds == ["genie_reorder_block"]


def test_the_error_tells_the_model_to_ask(db, agent_env) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001"], days_ago=3)
    chat = make_chat(
        db, user, scripted([lambda _: Reply(calls=[("reorder", {})]), say("Which dish?")])
    )
    chat.say("make it two")
    tool_messages = [m for m in chat.chain.calls[-1] if m.get("role") == "tool"]
    assert "Ask what they mean" in tool_messages[-1]["content"]


def test_an_explicit_repeat_request_still_reorders(db, agent_env) -> None:
    user = make_user(db)
    order_once(db, user, ["D0001"], days_ago=3, qty=2)
    chat = make_chat(
        db, user, scripted([lambda _: Reply(calls=[("reorder", {})]), say("Place the same order?")])
    )
    events = chat.say("same as last time")
    assert names(events, "tool_result")[0]["ok"] is True
    assert [i.dish_id for i in get_cart(db, user, NOW).items] == ["D0001"]


def test_the_prompt_limits_get_suggestions_to_vague_requests() -> None:
    system = prompts.build_system({"diet": "veg"}, {}, {})
    assert "ONLY when the request has no dish, cuisine, budget," in system
    assert "never reorder" in system
    assert prompts.PROMPT_VERSION == "genie-prompt-v9"

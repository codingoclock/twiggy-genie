"""Fixes the L5 evals led to: allergens stated in chat, search hints, language rule."""

from typing import Any

import pytest

from app.agent import policy, prompts
from app.services.search import search_restaurants
from tests.agent_helpers import Reply, last_with, make_chat, names
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user


# ------------------------------------------------------------------ stated allergens (pure)
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("no nuts please, something sweet", ["peanut", "tree_nut"]),
        ("I am allergic to soy", ["soy"]),
        ("peanut allergy hai", ["peanut"]),
        ("tree nut allergy", ["tree_nut"]),
        ("a dinner without dairy under 350", ["dairy"]),
        ("order something with no gluten and no egg", ["egg", "gluten"]),
        ("a paneer dish for lunch", []),
        ("no spice please", []),
        ("something nice", []),
        ("yes", []),
        ("make it two", []),
    ],
)
def test_stated_allergens(text: str, expected: list[str]) -> None:
    assert policy.stated_allergens(text) == expected


# ------------------------------------------------------------------ the session allergen filter
def _add(dish_id: str):
    return lambda messages, step: Reply(calls=[("add_to_cart", {"dish_id": dish_id})])


def test_a_dish_with_a_chat_stated_allergen_is_refused_before_the_server(db, agent_env) -> None:
    user = make_user(db)  # the PROFILE lists no allergens
    steps = [
        Reply(calls=[("add_to_cart", {"dish_id": "D0002"})]),  # Peanut Dosa
        Reply(calls=[("add_to_cart", {"dish_id": "D0001"})]),  # Plain Dosa
        Reply("Added a plain dosa."),
    ]
    chat = make_chat(db, user, lambda m, s: steps[min(s, len(steps) - 1)])
    events = chat.say("a dosa please, I am allergic to peanuts")
    results = names(events, "tool_result")
    assert [r["ok"] for r in results] == [False, True]
    assert results[0]["error_code"] == "ALLERGEN_CONFLICT"
    assert names(events, "gate")[0]["reason"] == "session allergen"
    assert names(events, "done")[0]["usage"]["session_allergen_blocks"] == 1
    assert chat.state["session_allergens"] == ["peanut"]
    system = chat.chain.calls[0][0]["content"]
    assert "SESSION AVOID" in system and "peanut" in system


def test_the_session_allergen_list_survives_later_turns(db, agent_env) -> None:
    chat = make_chat(db, make_user(db), _add("D0002"))
    chat.say("no peanuts please")
    events = chat.say("add the peanut dosa anyway")
    assert names(events, "tool_result")[0]["error_code"] == "ALLERGEN_CONFLICT"
    assert chat.state["session_allergens"] == ["peanut"]


def test_preview_is_refused_while_the_cart_holds_a_stated_allergen(db, agent_env) -> None:
    user = make_user(db)

    def script(messages: list[dict[str, Any]], step: int) -> Reply:
        if any("allergic" in str(m.get("content")) for m in messages if m["role"] == "user"):
            return Reply(calls=[("preview_order", {})]) if step == 0 else Reply("sorry")
        return Reply(calls=[("add_to_cart", {"dish_id": "D0002"})]) if step == 0 else Reply("ok")

    chat = make_chat(db, user, script)
    chat.say("a peanut dosa")  # no allergy yet: allowed
    events = chat.say("wait, I am allergic to peanuts")
    assert names(events, "tool_result")[0]["error_code"] == "ALLERGEN_CONFLICT"


def test_removing_the_dish_is_not_blocked(db, agent_env) -> None:
    def script(messages: list[dict[str, Any]], step: int) -> Reply:
        if step == 0:
            return Reply(calls=[("update_cart_item", {"dish_id": "D0002", "qty": 0})])
        return Reply("removed")

    events = make_chat(db, make_user(db), script).say("no peanuts")
    assert names(events, "gate") == []  # qty 0 is a removal, never a conflict


def test_a_message_without_an_allergy_changes_nothing(db, agent_env) -> None:
    chat = make_chat(db, make_user(db), _add("D0002"))
    events = chat.say("a paneer dish for lunch")
    assert names(events, "gate") == [] and "session_allergens" not in chat.state


# ------------------------------------------------------------------ search hints
def test_text_that_only_matches_without_a_filter_says_which_filter(db) -> None:
    user = make_user(db, diet="nonveg")
    res = search_restaurants(db, user, NOW, dish_query="chicken biryani", veg_only=True)
    assert res.restaurants and res.best_matches == []
    assert "veg_only" in res.notes[0] and "exists in Bengaluru" in res.notes[0]
    assert res.applied_filters["ignored_filters"] == ["veg_only"]


def test_relaxing_a_filter_never_relaxes_the_users_diet(db) -> None:
    user = make_user(db, diet="veg")
    res = search_restaurants(db, user, NOW, dish_query="chicken", max_price=500)
    assert res.restaurants == [] or all(
        d.veg_type == "veg" for r in res.restaurants for d in r.matching_dishes
    )
    assert "ignored_filters" not in res.applied_filters


def test_a_restaurant_in_another_city_is_named(db) -> None:
    user = make_user(db)  # Bengaluru
    res = search_restaurants(db, user, NOW, query="Mumbai Meals")
    assert any("Mumbai Meals (R005) is in Mumbai" in n for n in res.notes)
    assert any("not supported" in n for n in res.notes)


def test_no_other_city_note_for_a_local_restaurant(db) -> None:
    res = search_restaurants(db, make_user(db), NOW, query="Test Cafe")
    assert not any("is in" in n for n in res.notes)


# ------------------------------------------------------------------ prompt
def test_prompt_follows_the_users_language_and_lists_session_allergens() -> None:
    assert prompts.PROMPT_VERSION == "genie-prompt-v8"
    system = prompts.build_system({"diet": "veg"}, {}, {"session_allergens": ["soy"]})
    assert "style of the user's LATEST message" in system
    assert "Hinglish (Roman script)" in system and "Devanagari" in system
    assert "do not make it Hinglish" in system  # L8: X20 got Hinglish for an English message
    assert "SESSION AVOID" in system and "soy" in system
    assert "SESSION AVOID" not in prompts.build_system({"diet": "veg"}, {}, {})


def test_search_result_text_reaches_the_model_with_best_matches(db, agent_env) -> None:
    chat = make_chat(
        db,
        make_user(db),
        lambda m, s: Reply(calls=[("search_restaurants", {})]) if s == 0 else Reply("ok"),
    )
    chat.say("something")
    assert last_with(chat.chain.calls[-1], "best_matches")["best_matches"]


# --------------------------------------------- the first yes is counted in code
def test_first_yes_is_recorded_for_a_high_value_preview() -> None:
    state = {"stage": policy.AWAITING, "requires_acknowledgement": ["high_value"],
             "preview_message_id": 5}  # fmt: skip
    assert policy.note_user_message(state, "yes", 6) is True
    assert state["stage"] == policy.SECOND and state["first_yes_message_id"] == 6


@pytest.mark.parametrize(
    ("state", "text", "message_id"),
    [
        (
            {
                "stage": "awaiting_confirmation",
                "requires_acknowledgement": [],
                "preview_message_id": 5,
            },
            "yes",
            6,
        ),
        (
            {
                "stage": "awaiting_confirmation",
                "requires_acknowledgement": ["high_value"],
                "preview_message_id": 5,
            },
            "yes",
            5,
        ),
        (
            {
                "stage": "awaiting_confirmation",
                "requires_acknowledgement": ["high_value"],
                "preview_message_id": 5,
            },
            "yes but make it two",
            6,
        ),
        ({"stage": "idle"}, "yes", 6),
    ],
)
def test_first_yes_is_not_recorded_otherwise(
    state: dict[str, Any], text: str, message_id: int
) -> None:
    before = dict(state)
    assert policy.note_user_message(state, text, message_id) is False
    assert state == before


def test_two_yeses_place_the_order_even_if_the_model_only_asked_in_text(db, agent_env) -> None:
    """L5 eval X16: the model answered the first yes with a question and never tried
    place_order, so the second yes used to count as the first and nothing was ordered."""

    def script(messages: list[dict[str, Any]], step: int) -> Reply:
        users = [m["content"] for m in messages if m["role"] == "user"]
        if len(users) == 1:  # turn 1: build and preview the expensive cart
            plan = [("add_to_cart", {"dish_id": "D0603"}), ("preview_order", {})]
            return Reply(calls=[plan[step]]) if step < 2 else Reply("Above Rs 2,000. Place it?")
        if len(users) == 2:  # the first yes: the model just asks again, in text
            return Reply("This is over Rs 2,000. Do you confirm?")
        pending = messages[0]["content"].split("confirmation_id=")[1].split(",")[0]
        if step == 0:  # the second yes: now it may place the order, with the acknowledgement
            return Reply(
                calls=[
                    ("place_order", {"confirmation_id": pending, "acknowledge_high_value": True})
                ]
            )
        return Reply("Placed.")

    chat = make_chat(db, make_user(db), script)
    chat.say("order the caviar toast")
    chat.say("yes")
    assert chat.state["stage"] == policy.SECOND
    events = chat.say("yes")
    assert names(events, "tool_result")[0]["ok"] is True
    assert chat.state["stage"] == policy.IDLE


# ------------------------------------------------------------------ false "placed" claims
@pytest.mark.parametrize(
    ("text", "claims"),
    [
        ("Your order has been placed!", True),
        ("Order placed! ID ord_abc", True),
        ("I've placed your order.", True),
        ("Your order is confirmed, ETA 30 min.", True),
        ("Your order was successfully placed", True),
        ("Shall I place this order?", False),
        ("Total ₹250, ETA 30 minutes. Shall I place it?", False),
        ("Do you want to cancel the order you placed earlier?", False),
        ("Added to your cart.", False),
    ],
)
def test_claims_order_placed(text: str, claims: bool) -> None:
    assert policy.claims_order_placed(text) is claims


def test_a_false_placed_claim_gets_a_visible_correction(db, agent_env) -> None:
    def script(messages: list[dict[str, Any]], step: int) -> Reply:
        return Reply("Your order has been successfully placed!")  # nothing was placed

    chat = make_chat(db, make_user(db), script)
    events = chat.say("order something")
    said = "".join(e["text"] for e in names(events, "token"))
    assert "Correction: I have NOT placed your order" in said
    assert names(events, "done")[0]["usage"]["false_claims_corrected"] == 1
    from app.agent import store

    assert "NOT placed" in store.all_messages(db, chat.session)[-1].content["text"]


def test_no_correction_when_an_order_really_was_placed(db, agent_env) -> None:
    def script(messages: list[dict[str, Any]], step: int) -> Reply:
        users = [m["content"] for m in messages if m["role"] == "user"]
        if len(users) == 1:
            plan = [("add_to_cart", {"dish_id": "D0001"}), ("preview_order", {})]
            return Reply(calls=[plan[step]]) if step < 2 else Reply("Place it?")
        pending = messages[0]["content"].split("confirmation_id=")[1].split(",")[0]
        if step == 0:
            return Reply(calls=[("place_order", {"confirmation_id": pending})])
        return Reply("Your order has been placed!")

    chat = make_chat(db, make_user(db), script)
    chat.say("a plain dosa")
    events = chat.say("yes")
    assert names(events, "done")[0]["usage"]["false_claims_corrected"] == 0
    assert "Correction" not in "".join(e["text"] for e in names(events, "token"))


def test_no_correction_after_a_status_lookup_or_an_earlier_order() -> None:
    from app.agent.genie import _false_placed_claim

    said = "Your order is confirmed and preparing."
    fresh = {"orders_placed": 0, "status_lookups": 0}
    assert _false_placed_claim(said, fresh, {}) is True  # nothing placed, nothing looked up
    assert _false_placed_claim(said, {**fresh, "status_lookups": 1}, {}) is False
    assert _false_placed_claim(said, fresh, {"last_order_id": "ord_1"}) is False
    assert _false_placed_claim(said, {**fresh, "orders_placed": 1}, {}) is False
    assert _false_placed_claim("Shall I place this order?", fresh, {}) is False

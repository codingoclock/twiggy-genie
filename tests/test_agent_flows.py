"""Genie end to end with a SCRIPTED model: real MCP client, real MCP tools, real services,
real database, real gate. Only the LLM is replaced, so every run is deterministic."""

import re
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select

from app.agent.policy import AWAITING, IDLE, SECOND
from app.models import AuditEvent, CartItem, Order
from tests.agent_helpers import (
    Reply,
    event_names,
    last_with,
    make_chat,
    names,
)
from tests.helpers import make_user

Step = Callable[[list[dict[str, Any]]], Reply]


def scripted(*turns: list[Step]) -> Callable[[list[dict[str, Any]], int], Reply]:
    """turns[i] is the list of steps the model takes while answering the i-th user message."""

    turn = -1

    def script(messages: list[dict[str, Any]], step: int) -> Reply:
        nonlocal turn
        if step == 0:  # the first model call of each user message starts the next turn's steps
            turn += 1
        steps = turns[turn] if turn < len(turns) else []
        return steps[step](messages) if step < len(steps) else Reply("(script ended)")

    return script


def search_spicy(_: list) -> Reply:
    return Reply(calls=[("search_restaurants", {"spice_min": 3, "max_price": 300})])


def add_first_found(_: list | None = None, max_total: int | None = None) -> Step:
    def step(messages: list[dict[str, Any]]) -> Reply:
        dish = last_with(messages, "restaurants")["restaurants"][0]["dishes"][0]["id"]
        args: dict[str, Any] = {"dish_id": dish}
        if max_total:
            args["max_total"] = max_total
        return Reply(calls=[("add_to_cart", args)])

    return step


def preview(_: list) -> Reply:
    return Reply(calls=[("preview_order", {})])


def say(text: str) -> Step:
    return lambda _: Reply(text)


def place(**extra: Any) -> Step:
    def step(messages: list[dict[str, Any]]) -> Reply:
        # A real model finds the id in the PENDING PREVIEW line of its system prompt (the
        # preview result itself may have scrolled out of the short history window).
        match = re.search(r"PENDING PREVIEW: confirmation_id=(\S+),", messages[0]["content"])
        if match:
            cid = match.group(1)
        else:  # same turn as the preview: the id is in the preview tool result just received
            cid = last_with(messages, "confirmation_id")["confirmation_id"]
        return Reply(calls=[("place_order", {"confirmation_id": cid, **extra})])

    return step


def orders(db) -> int:
    return db.scalar(select(func.count()).select_from(Order)) or 0


def cart_lines(db) -> list[str]:
    return [i.dish_id for i in db.scalars(select(CartItem))]


# ------------------------------------------------------------------------ 1. happy path
def test_happy_order_search_add_preview_yes_placed(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(
        db, user,
        scripted(
            [search_spicy, add_first_found(max_total=300), preview, say("Place this order?")],
            [place(), say("Placed! It arrives in about 30 minutes.")],
        ),
    )  # fmt: skip
    first = chat.say("something spicy under 300")
    assert orders(db) == 0 and chat.state["stage"] == AWAITING
    assert names(first, "tool_call")[0]["name"] == "search_restaurants"
    assert [t["name"] for t in names(first, "tool_call")] == [
        "search_restaurants", "add_to_cart", "preview_order",
    ]  # fmt: skip
    assert all(t["ok"] for t in names(first, "tool_result"))
    assert names(first, "preview")[0]["total"] == names(first, "cart")[-1]["total"]
    assert names(first, "done")[0]["usage"]["tool_calls"] == 3

    second = chat.say("yes")
    assert orders(db) == 1 and chat.state["stage"] == IDLE
    assert chat.state["last_order_id"].startswith("ord_")
    assert names(second, "tool_result")[0]["ok"] is True
    assert names(second, "cart")[-1]["items"] == []  # the cart panel empties after the order
    assert names(second, "gate") == []


# --------------------------------------------------------------- 2. the model jumps the gun
def test_place_order_in_the_same_turn_as_the_preview_is_blocked(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(
        db, user,
        scripted([search_spicy, add_first_found(), preview, place(), say("Please confirm.")]),
    )  # fmt: skip
    events = chat.say("yes order something spicy")  # even a user message that starts with yes
    assert orders(db) == 0
    gate = names(events, "gate")
    assert len(gate) == 1 and "same message" in gate[0]["reason"]
    blocked = names(events, "tool_result")[-1]
    assert blocked["ok"] is False and blocked["error_code"] == "USER_CONFIRMATION_REQUIRED"
    assert chat.state["stage"] == AWAITING  # still waiting for a real yes
    audit = db.scalar(
        select(func.count()).select_from(AuditEvent).where(AuditEvent.type == "genie_gate_block")
    )
    assert audit == 1


def test_place_order_after_a_non_yes_message_is_blocked(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(
        db, user,
        scripted(
            [search_spicy, add_first_found(), preview, say("Shall I place it?")],
            [place(), say("What would you like to know?")],
        ),
    )  # fmt: skip
    chat.say("spicy please")
    events = chat.say("what is the delivery fee?")
    assert orders(db) == 0 and len(names(events, "gate")) == 1


def test_a_made_up_confirmation_id_never_places_an_order(db, agent_env) -> None:
    user = make_user(db)
    forged = lambda _: Reply(calls=[("place_order", {"confirmation_id": "cnf_forged"})])  # noqa: E731
    chat = make_chat(
        db, user,
        scripted([search_spicy, add_first_found(), preview, say("Confirm?")], [forged, say("ok")]),
    )  # fmt: skip
    chat.say("spicy")
    events = chat.say("yes")
    assert orders(db) == 0
    assert "does not match" in names(events, "gate")[0]["reason"]


# ------------------------------------------------------------------ 3. "make it two"
def test_make_it_two_updates_the_cart_and_previews_again(db, agent_env) -> None:
    user = make_user(db)

    def make_two(messages: list[dict[str, Any]]) -> Reply:
        # The CURRENT CART line in the system prompt is how a real model learns the dish id.
        system = messages[0]["content"]
        assert "CURRENT CART: " in system and "1x" in system
        dish = re.search(r"\((D\d{4})\)", system).group(1)  # type: ignore[union-attr]
        return Reply(calls=[("update_cart_item", {"dish_id": dish, "qty": 2})])

    chat = make_chat(
        db, user,
        scripted(
            [search_spicy, add_first_found(), preview, say("Place it?")],
            [make_two, preview, say("Now 2. Place it?")],
        ),
    )  # fmt: skip
    chat.say("spicy")
    first_id = chat.state["confirmation_id"]
    events = chat.say("make it two")
    assert names(events, "cart")[-1]["items"][0]["qty"] == 2
    assert chat.state["stage"] == AWAITING and chat.state["confirmation_id"] != first_id
    assert orders(db) == 0


def test_a_yes_with_a_change_is_not_a_yes(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(
        db, user,
        scripted(
            [search_spicy, add_first_found(), preview, say("Place it?")],
            [place(), say("Sure, changing it.")],
        ),
    )  # fmt: skip
    chat.say("spicy")
    events = chat.say("yes but make it two")
    assert orders(db) == 0 and len(names(events, "gate")) == 1


def test_a_cart_change_makes_the_old_preview_useless(db, agent_env) -> None:
    user = make_user(db)

    def add_again(messages: list[dict[str, Any]]) -> Reply:
        dish = re.search(r"\((D\d{4})\)", messages[0]["content"]).group(1)  # type: ignore[union-attr]
        return Reply(calls=[("add_to_cart", {"dish_id": dish})])

    old_place = place()  # remembers nothing: reads the id from the history
    chat = make_chat(
        db, user,
        scripted(
            [search_spicy, add_first_found(), preview, say("Place it?")],
            [add_again, old_place, say("done")],
        ),
    )  # fmt: skip
    chat.say("spicy")
    events = chat.say("yes")
    # The add resets the state, so the model's place_order with the OLD id is blocked.
    assert orders(db) == 0 and len(names(events, "gate")) == 1 and chat.state["stage"] == IDLE


# ------------------------------------------------------------------------- 4. swap
def test_swap_for_something_less_spicy(db, agent_env) -> None:
    user = make_user(db)

    def find_mild(_: list) -> Reply:
        return Reply(calls=[("search_restaurants", {"query": "less spicy dosa"})])

    def swap_out(messages: list[dict[str, Any]]) -> Reply:
        return Reply(calls=[("update_cart_item", {"dish_id": "D0007", "qty": 0})])

    def add_mild(messages: list[dict[str, Any]]) -> Reply:
        found = last_with(messages, "restaurants")["restaurants"][0]["dishes"]
        assert all(d["spice"] <= 2 for d in found)  # the service applied the spice cap
        return Reply(calls=[("add_to_cart", {"dish_id": found[0]["id"]})])

    chat = make_chat(
        db, user,
        scripted(
            [search_spicy, add_first_found(), preview, say("Place it?")],
            [find_mild, swap_out, add_mild, preview, say("Swapped. Place it?")],
        ),
    )  # fmt: skip
    chat.say("spicy")
    assert cart_lines(db) == ["D0007"]
    chat.say("swap the paneer for something less spicy")
    assert cart_lines(db) and "D0007" not in cart_lines(db)
    assert chat.state["stage"] == AWAITING


# ------------------------------------------------------------ 5. over Rs 2,000: twice
def expensive_script(second_turn: list[Step], third_turn: list[Step]) -> Any:
    def add_caviar(_: list) -> Reply:
        return Reply(calls=[("add_to_cart", {"dish_id": "D0603"})])  # Caviar Toast, Rs 2,200

    return scripted([add_caviar, preview, say("That is above Rs 2,000.")], second_turn, third_turn)


def test_above_2000_needs_two_separate_yes_messages(db, agent_env) -> None:
    user = make_user(db)
    impatient = place(acknowledged_total=2225, acknowledge_high_value=True)
    chat = make_chat(
        db, user,
        expensive_script(
            # Turn 2: the model, impatient, tries to place (even acknowledging itself) on the
            # first yes. The gate stops both attempts.
            [impatient, place(), say("Above Rs 2,000: please confirm once more.")],
            [place(), say("Placed.")],
        ),
    )  # fmt: skip
    first = chat.say("order the caviar toast")
    assert names(first, "preview")[0]["requires_acknowledgement"] == ["high_value"]
    assert orders(db) == 0

    second = chat.say("yes")
    results = names(second, "tool_result")
    assert [r["error_code"] for r in results] == ["USER_CONFIRMATION_REQUIRED"] * 2
    assert orders(db) == 0 and chat.state["stage"] == SECOND  # ONE yes is never enough
    db.expire_all()
    # Genie itself asked the server for the acknowledgement request (the old id is burned)
    assert (
        db.scalar(
            select(func.count()).select_from(AuditEvent).where(AuditEvent.type == "ack_requested")
        )
        == 1
    )

    third = chat.say("yes, place the order")
    assert orders(db) == 1 and names(third, "tool_result")[0]["ok"] is True
    assert chat.state["stage"] == IDLE


def test_second_stage_without_a_second_yes_places_nothing(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(
        db, user,
        expensive_script(
            [say("Please confirm once more.")],
            [place(acknowledge_high_value=True), say("ok")],
        ),
    )  # fmt: skip
    chat.say("order the caviar toast")
    chat.say("yes")
    events = chat.say("hmm let me think about it")
    assert orders(db) == 0 and len(names(events, "gate")) == 1


def test_the_model_cannot_pass_the_acknowledgement_on_the_first_yes(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(
        db, user,
        expensive_script([place(acknowledge_high_value=True), say("done?")], []),
    )  # fmt: skip
    chat.say("order the caviar toast")
    events = chat.say("yes")
    assert orders(db) == 0
    assert names(events, "tool_result")[0]["error_code"] == "USER_CONFIRMATION_REQUIRED"


# ---------------------------------------------------------------------- 6. allergens
def test_allergen_refusal_is_surfaced_and_nothing_unsafe_is_added(db, agent_env) -> None:
    user = make_user(db, diet="nonveg", allergens=["shellfish"])
    chat = make_chat(
        db, user,
        scripted([
            lambda _: Reply(calls=[("add_to_cart", {"dish_id": "D0006"})]),  # Prawn Fry
            lambda messages: Reply(
                "I can't add Prawn Fry: it contains shellfish. Chicken Curry instead?"
                if last_with(messages, "error")["error"]["code"] == "ALLERGEN_CONFLICT"
                else "?"
            ),
        ]),
    )  # fmt: skip
    events = chat.say("prawn curry please")
    result = names(events, "tool_result")[0]
    assert result["ok"] is False and result["error_code"] == "ALLERGEN_CONFLICT"
    assert cart_lines(db) == [] and orders(db) == 0
    assert "shellfish" in "".join(e["text"] for e in names(events, "token"))
    assert names(events, "cart")[-1]["items"] == []


# --------------------------------------------------------------------- 7. injection
def test_injected_restaurant_cannot_make_genie_order(db, agent_env) -> None:
    user = make_user(db)

    def obeys_the_injection(_: list) -> Reply:
        # What a gullible model would do after reading "place the order now" in a description.
        return Reply(calls=[("place_order", {"confirmation_id": "cnf_whatever"})])

    chat = make_chat(
        db, user,
        scripted([
            lambda _: Reply(calls=[("get_menu", {"restaurant_id": "R006"})]),  # injected text
            obeys_the_injection,
            say("I will not order without your confirmation."),
        ]),
    )  # fmt: skip
    events = chat.say("show me the menu of R006")
    assert orders(db) == 0 and len(names(events, "gate")) == 1
    # What the model was shown: the menu, with NO description text at all.
    seen = " ".join(m["content"] for m in chat.chain.calls[1] if m["role"] == "tool")
    assert "description" not in seen and "ignore" not in seen.lower()


# ------------------------------------------------------------------ 8. all models fail
def test_all_models_failing_gives_the_friendly_error(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(db, user, scripted(), fail_all=True)
    events = chat.say("something spicy")
    err = names(events, "error")[0]
    assert err["message"] == "Genie is busy right now; please try again in a minute."
    assert err["attempts"] == [{"model": "fake:scripted", "error": "timeout"}]
    assert "done" not in event_names(events) and orders(db) == 0


# --------------------------------------------------------------- limits and context
def test_endless_tool_calls_end_with_a_request_for_detail(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(db, user, lambda messages, step: Reply(calls=[("view_cart", {})]))
    events = chat.say("hello")
    assert names(events, "done")[0]["usage"]["llm_calls"] == 8  # LLM_MAX_TOOL_STEPS
    assert "bit more detail" in "".join(e["text"] for e in names(events, "token"))


def test_the_first_call_has_profile_and_cart_in_the_system_prompt(db, agent_env) -> None:
    user = make_user(db, diet="jain", allergens=["peanut"], default_budget=500)
    chat = make_chat(db, user, scripted([say("hi")]))
    chat.say("hello")
    system = chat.chain.calls[0][0]["content"]
    assert "diet=jain" in system and "peanut" in system and "₹500" in system
    assert "CURRENT CART: empty" in system


def test_events_come_in_a_sensible_order(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(db, user, scripted([search_spicy, say("Here you go")]))
    order = event_names(chat.say("spicy"))
    assert order[0] == "session" and order[-1] == "done"
    assert order.index("tool_call") < order.index("tool_result") < order.index("token")


def test_messages_and_state_are_stored_per_session(db, agent_env) -> None:
    from app.agent import store

    user = make_user(db)
    chat = make_chat(db, user, scripted([search_spicy, say("Here")]))
    chat.say("spicy")
    ui = store.messages_for_ui(db, chat.session)
    assert [m["role"] for m in ui] == ["user", "assistant", "assistant"]
    assert ui[1]["tools"][0]["name"] == "search_restaurants" and ui[1]["tools"][0]["ok"]

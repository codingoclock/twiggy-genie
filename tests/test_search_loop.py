"""L5 Step 1: the search loop fix (best_matches, the per-turn search budget, one-search flows).

Evidence behind it: a Bengaluru veg user asked for "something like biryani"; the city has no
biryani at all, the model searched 3 times hoping for a different answer (31 s, 7 LLM calls).
"""

from typing import Any

from app.agent.genie import SEARCH_BUDGET_NOTE
from app.models import AuditEvent
from app.services.search import search_restaurants
from tests.agent_helpers import Reply, event_names, last_with, make_chat, names
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user


# ------------------------------------------------------------------ best_matches
def test_best_matches_are_the_top_dishes_across_restaurants(db) -> None:
    user = make_user(db)
    res = search_restaurants(db, user, NOW, max_price=400)
    assert 1 <= len(res.best_matches) <= 3
    # Ordered: orderable first, then rating (descending), then ETA.
    keys = [
        (
            not b.orderable,
            -next(
                d.rating for r in res.restaurants for d in r.matching_dishes if d.id == b.dish_id
            ),
            b.eta_minutes,
        )
        for b in res.best_matches
    ]
    assert keys == sorted(keys)
    # Each one names its restaurant, so one search is enough to act on.
    first = res.best_matches[0]
    assert first.restaurant_id.startswith("R") and first.dish_id.startswith("D")


def test_best_matches_never_contain_an_unsafe_dish(db) -> None:
    user = make_user(db, diet="veg", allergens=["peanut"])
    res = search_restaurants(db, user, NOW)
    safe_ids = {d.id for r in res.restaurants for d in r.matching_dishes}
    assert res.best_matches and {b.dish_id for b in res.best_matches} <= safe_ids
    assert all(b.veg_type == "veg" for b in res.best_matches)
    assert "D0004" not in {b.dish_id for b in res.best_matches}  # contains peanut


def test_a_text_fallback_has_no_best_matches(db) -> None:
    user = make_user(db)
    res = search_restaurants(db, user, NOW, dish_query="zzzz")
    assert res.restaurants and res.best_matches == []
    assert "do not search again" in res.notes[0]


def test_old_fields_are_unchanged(db) -> None:
    """Contract: best_matches is additive; every earlier field is still there."""
    dump = search_restaurants(db, make_user(db), NOW).model_dump()
    for key in ("restaurants", "total_matches", "applied_filters", "warnings", "notes"):
        assert key in dump


# ------------------------------------------------------------------ search budget in Genie
def _search_three_times(messages: list[dict[str, Any]], step: int) -> Reply:
    if step < 3:
        return Reply(calls=[("search_restaurants", {"max_price": 300 + step})])
    return Reply("Here you go.")


def test_third_search_gets_the_steering_note(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(db, user, _search_three_times)
    events = chat.say("something")
    assert names(events, "tool_result") and event_names(events)[-1] == "done"
    results = [m["content"] for m in chat.chain.calls[-1] if m["role"] == "tool"]
    assert len(results) == 3
    assert SEARCH_BUDGET_NOTE not in results[0] and SEARCH_BUDGET_NOTE not in results[1]
    assert SEARCH_BUDGET_NOTE in results[2]  # steer, not fail: the result is still there
    assert "best_matches" in results[2]
    usage = names(events, "done")[0]["usage"]
    assert usage["searches"] == 3 and usage["search_budget_notes"] == 1


def test_two_searches_get_no_note(db, agent_env) -> None:
    def script(messages: list[dict[str, Any]], step: int) -> Reply:
        if step < 2:
            return Reply(calls=[("search_restaurants", {"max_price": 300})])
        return Reply("ok")

    chat = make_chat(db, make_user(db), script)
    events = chat.say("something")
    assert names(events, "done")[0]["usage"]["search_budget_notes"] == 0
    assert all(SEARCH_BUDGET_NOTE not in m.get("content", "") for m in chat.chain.calls[-1])


def test_the_budget_resets_every_turn(db, agent_env) -> None:
    chat = make_chat(db, make_user(db), _search_three_times)
    chat.say("one")
    events = chat.say("two")
    assert names(events, "done")[0]["usage"]["search_budget_notes"] == 1  # not 2: counted per turn


# ------------------------------------------------------------------ end to end
def test_a_biryani_request_completes_with_one_search(db, agent_env) -> None:
    """Search once, add the best match, preview: 3 tool calls, one search, no budget note."""

    def script(messages: list[dict[str, Any]], step: int) -> Reply:
        if step == 0:
            return Reply(calls=[("search_restaurants", {"dish_query": "biryani"})])
        if step == 1:
            best = last_with(messages, "best_matches")["best_matches"][0]
            return Reply(calls=[("add_to_cart", {"dish_id": best["dish_id"]})])
        if step == 2:
            return Reply(calls=[("preview_order", {})])
        return Reply("Veg Biryani is ready. Shall I place this order?")

    chat = make_chat(db, make_user(db), script)
    events = chat.say("something like biryani")
    usage = names(events, "done")[0]["usage"]
    assert usage["searches"] == 1 and usage["tool_calls"] == 3 and usage["search_budget_notes"] == 0
    assert names(events, "preview") and not names(events, "gate")
    assert db.query(AuditEvent).filter(AuditEvent.type == "genie_gate_block").count() == 0

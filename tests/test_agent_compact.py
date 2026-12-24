"""Tool-result compaction and history trimming (the Groq 8K-tokens-per-minute defence)."""

import json

from app.agent.compact import compact_result, summarize_result, trim_history
from app.services.search import get_menu, search_restaurants
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user


def test_search_results_keep_ids_names_prices_and_drop_descriptions(db) -> None:
    user = make_user(db, diet="nonveg")
    res = search_restaurants(db, user, NOW, limit=50)
    raw = res.model_dump(mode="json")
    assert "description" in json.dumps(raw)  # the raw result has them...
    text = compact_result("search_restaurants", True, raw)
    out = json.loads(text)
    assert "description" not in text and "untrusted" not in text  # ...the LLM never sees them
    assert len(out["restaurants"]) <= 5
    assert all(len(r["dishes"]) <= 3 for r in out["restaurants"])
    first = out["restaurants"][0]
    assert {"id", "name", "dishes"} <= set(first)
    assert {"id", "name", "price"} <= set(first["dishes"][0])


def test_menu_keeps_ids_prices_and_hidden_names(db) -> None:
    user = make_user(db, diet="nonveg", allergens=["peanut"])
    raw = get_menu(db, user, NOW, "R001").model_dump(mode="json")
    out = json.loads(compact_result("get_menu", True, raw))
    assert {"id", "name", "price"} <= set(out["dishes"][0])
    assert [h["name"] for h in out["hidden_for_safety"]] == ["Peanut Dosa"]
    assert "description" not in out


def test_menu_is_capped_at_twelve_dishes() -> None:
    dishes = [
        {"id": f"D{i:04d}", "name": f"Dish {i}", "price": 100, "veg_type": "veg", "spice_level": 1}
        for i in range(30)
    ]
    raw = {
        "restaurant_id": "R001", "name": "X", "orderable": True,
        "availability": {"state": "OPEN"}, "dishes": dishes,
        "hidden_for_your_safety": [], "hidden_count": 0,
    }  # fmt: skip
    out = json.loads(compact_result("get_menu", True, raw))
    assert len(out["dishes"]) == 12 and out["more_dishes"] == 18


def test_errors_keep_code_and_message() -> None:
    err = {
        "error": {"code": "ALLERGEN_CONFLICT", "message": "Contains peanut.", "details": {"x": 1}}
    }
    out = json.loads(compact_result("add_to_cart", False, err))
    assert (
        out["error"]["code"] == "ALLERGEN_CONFLICT"
        and out["error"]["message"] == "Contains peanut."
    )


def test_preview_keeps_the_confirmation_id_and_total() -> None:
    raw = {
        "confirmation_id": "cnf_abc", "expires_at": "x", "restaurant_id": "R001",
        "restaurant_name": "A", "items": [{"dish_id": "D0001", "name": "Dosa", "qty": 2,
        "unit_price": 1, "current_price": 1, "line_total": 240}], "subtotal": 240,
        "delivery_fee": 25, "total": 265, "eta_minutes": 30, "delivery_address": "12 Street",
        "warnings": [], "requires_acknowledgement": ["high_value"], "next_step": "..." * 50,
    }  # fmt: skip
    out = json.loads(compact_result("preview_order", True, raw))
    assert out["confirmation_id"] == "cnf_abc" and out["total"] == 265
    assert out["requires_acknowledgement"] == ["high_value"] and "next_step" not in out


def test_any_result_is_capped() -> None:
    raw = {"x": "y" * 20000}
    assert len(compact_result("get_profile", True, raw)) <= 6000


def test_summaries_are_short_and_describe_the_outcome() -> None:
    assert summarize_result("search_restaurants", True, {"restaurants": [1, 2]}) == "2 restaurants"
    assert summarize_result("add_to_cart", False, {"error": {"message": "No."}}) == "No."


# ---------------------------------------------------------------- history trimming
def msgs() -> list[dict]:
    return [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a", "content": "{}"},
        {"role": "tool", "tool_call_id": "b", "content": "{}"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
    ]


def test_trim_keeps_everything_when_it_fits() -> None:
    assert len(trim_history(msgs(), 12)) == 7


def test_trim_never_starts_inside_a_tool_exchange() -> None:
    # A cut after 5 messages would start at a tool result: it must advance to a user message.
    out = trim_history(msgs(), 5)
    assert out[0]["role"] == "user" and [m["content"] for m in out] == ["u2", "a2"]


def test_trim_never_keeps_a_tool_without_its_call() -> None:
    for n in range(1, 8):
        out = trim_history(msgs(), n)
        call_ids = {c["id"] for m in out for c in m.get("tool_calls", [])}
        for m in out:
            if m["role"] == "tool":
                assert m["tool_call_id"] in call_ids
        assert not out or out[0]["role"] == "user"


def test_trim_zero_is_empty() -> None:
    assert trim_history(msgs(), 0) == []


def test_old_tool_results_are_trimmed_but_the_current_turn_is_not() -> None:
    from app.agent.compact import OLD_RESULT_CHARS, shrink_old_results

    big = "x" * 2000
    history = [
        {"role": "user", "content": "u1"},
        {"role": "tool", "tool_call_id": "a", "content": big},
        {"role": "user", "content": "u2"},
        {"role": "tool", "tool_call_id": "b", "content": big},
    ]
    out = shrink_old_results(history)
    assert len(out[1]["content"]) < OLD_RESULT_CHARS + 40 and "trimmed" in out[1]["content"]
    assert out[3]["content"] == big  # results of the turn in progress are untouched
    assert history[1]["content"] == big  # and the input is not modified

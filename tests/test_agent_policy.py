"""ask-vs-act in code: is_explicit_yes, the confirmation state machine and the gate (pure)."""

import pytest

from app.agent import policy
from app.agent.policy import (
    AWAITING,
    IDLE,
    SECOND,
    apply_result,
    check_place_order,
    is_explicit_yes,
)

YES = [
    "yes", "Yes", "YES!", "yes.", "yeah", "yep", "yup", "y", "ya", "ok", "okay", "OK",
    "confirm", "confirmed", "place it", "place the order", "Place order", "go ahead", "do it",
    "sure", "yes please", "yes, place the order", "Yes, place the order.", "haan", "ha", "han",
    "theek hai", "Theek hai", "thik hai", "kar do", "order kar do", "chalega", "haan kar do",
    "yes yes", "ok go ahead", "yes please go ahead", "sure, do it", "👍", "✅", "okay thanks",
    "bilkul", "yes thanks", "Yes, go ahead.", "  yes  ", "yes\n", "haan theek hai", "yes now",
]  # fmt: skip

NOT_YES = [
    "no", "nope", "nahi", "nahin", "not yet", "Not yet.", "don't", "dont place it", "wait",
    "hold on", "hold", "cancel", "cancel it", "change it", "mat karo", "ruk", "ruko", "stop",
    "yes but make it two", "yes, but add a coke", "ok but cheaper", "yes cancel", "yes no",
    "yes?", "ok?", "is it spicy?", "what is the total", "place it later", "do it later",
    "not now", "ok not now", "yes wait", "haan nahi", "kar do mat", "", "   ", "hmm",
    "make it two", "yes " + "very " * 10 + "much", "theek", "hai", "please", "thanks",
    "yes और", "yes 2", "order", "the order", "yes, place the order for my friend",
    "ok so what's the delivery fee",
]  # fmt: skip


@pytest.mark.parametrize("text", YES)
def test_plain_yes(text: str) -> None:
    assert is_explicit_yes(text), text


@pytest.mark.parametrize("text", NOT_YES)
def test_not_a_plain_yes(text: str) -> None:
    assert not is_explicit_yes(text), text


def test_enough_cases() -> None:
    assert len(YES) + len(NOT_YES) >= 40


# ------------------------------------------------------------------ state machine
def awaiting(requires: list[str] | None = None, msg: int = 1) -> dict:
    return apply_result(
        policy.new_state(),
        "preview_order",
        True,
        {"confirmation_id": "cnf_a", "total": 205, "requires_acknowledgement": requires or []},
        msg,
        "2026-12-21T12:00:00+05:30",
    )


def test_preview_enters_awaiting_confirmation() -> None:
    s = awaiting()
    assert (
        s["stage"] == AWAITING and s["confirmation_id"] == "cnf_a" and s["preview_message_id"] == 1
    )


def test_failed_preview_changes_nothing() -> None:
    s = apply_result(policy.new_state(), "preview_order", False, {"error": {}}, 1, "t")
    assert s["stage"] == IDLE


@pytest.mark.parametrize("tool", ["add_to_cart", "update_cart_item", "clear_cart"])
def test_cart_change_resets_to_idle(tool: str) -> None:
    assert apply_result(awaiting(), tool, True, {}, 2, "t")["stage"] == IDLE


def test_failed_cart_change_keeps_the_preview() -> None:
    s = apply_result(
        awaiting(), "add_to_cart", False, {"error": {"code": "ALLERGEN_CONFLICT"}}, 2, "t"
    )
    assert s["stage"] == AWAITING


def test_successful_order_goes_idle_and_records_the_id() -> None:
    s = apply_result(awaiting(), "place_order", True, {"order_id": "ord_1"}, 2, "t")
    assert s == {"stage": IDLE, "last_order_id": "ord_1"}


def test_ack_error_moves_to_second_stage_once() -> None:
    err = {"error": {"code": "HIGH_VALUE_ACK_REQUIRED"}}
    s = apply_result(awaiting(["high_value"]), "place_order", False, err, 2, "t")
    assert s["stage"] == SECOND and s["first_yes_message_id"] == 2
    again = apply_result(s, "place_order", False, err, 3, "t")
    assert again["first_yes_message_id"] == 2  # a later failure does not move it


def test_other_place_order_failure_kills_the_preview() -> None:
    err = {"error": {"code": "CONFIRMATION_EXPIRED"}}
    assert apply_result(awaiting(), "place_order", False, err, 2, "t")["stage"] == IDLE


# ------------------------------------------------------------------------ the gate
def test_gate_blocks_without_a_preview() -> None:
    d = check_place_order(policy.new_state(), {"confirmation_id": "cnf_a"}, "yes", 5)
    assert not d.allowed and "no preview" in (d.reason or "")


def test_gate_blocks_without_a_yes() -> None:
    d = check_place_order(awaiting(), {"confirmation_id": "cnf_a"}, "what about the fee?", 2)
    assert not d.allowed


def test_gate_blocks_a_mismatched_confirmation_id() -> None:
    d = check_place_order(awaiting(), {"confirmation_id": "cnf_other"}, "yes", 2)
    assert not d.allowed and "does not match" in (d.reason or "")


def test_gate_blocks_preview_and_order_in_the_same_message() -> None:
    d = check_place_order(awaiting(msg=2), {"confirmation_id": "cnf_a"}, "yes", 2)
    assert not d.allowed and "same message" in (d.reason or "")


def test_gate_allows_a_yes_in_a_later_message() -> None:
    d = check_place_order(awaiting(), {"confirmation_id": "cnf_a"}, "Yes, place the order.", 2)
    assert d.allowed


def test_gate_blocks_after_a_cart_change() -> None:
    s = apply_result(awaiting(), "update_cart_item", True, {}, 2, "t")
    assert not check_place_order(s, {"confirmation_id": "cnf_a"}, "yes", 3).allowed


def test_acks_are_stripped_on_the_first_yes() -> None:
    args = {
        "confirmation_id": "cnf_a",
        "acknowledge_high_value": True,
        "acknowledge_over_budget": True,
    }
    d = check_place_order(awaiting(["high_value"]), args, "yes", 2)
    assert d.allowed and d.stripped_acks
    assert "acknowledge_high_value" not in d.args and "acknowledge_over_budget" not in d.args


def test_the_first_yes_of_a_two_yes_order_places_nothing() -> None:
    err = {"error": {"code": "HIGH_VALUE_ACK_REQUIRED"}}
    second = apply_result(awaiting(["high_value"]), "place_order", False, err, 2, "t")
    args = {"confirmation_id": "cnf_a", "acknowledged_total": 205}
    d = check_place_order(second, args, "yes", 2)  # same message as the first yes
    assert not d.allowed and d.message == policy.SECOND_YES_MESSAGE


def test_after_a_second_separate_yes_the_model_acknowledgement_is_dropped() -> None:
    err = {"error": {"code": "HIGH_VALUE_ACK_REQUIRED"}}
    second = apply_result(awaiting(["high_value"]), "place_order", False, err, 2, "t")
    args = {"confirmation_id": "cnf_a", "acknowledged_total": 1, "acknowledge_high_value": True}
    d = check_place_order(second, args, "yes", 3)
    assert d.allowed and d.second_yes and d.stripped_acks
    assert d.args == {"confirmation_id": "cnf_a"}  # Genie adds its own acknowledged_total


def test_acknowledged_args_echo_the_total_once_per_needed_ack() -> None:
    both = {"requires_acknowledgement": ["high_value", "over_budget"]}
    assert policy.acknowledged_args(both, "cnf_b", 2225) == {
        "confirmation_id": "cnf_b",
        "acknowledged_total": 2225,
        "acknowledged_over_budget_total": 2225,
    }
    only_budget = {"requires_acknowledgement": ["over_budget"]}
    assert policy.acknowledged_args(only_budget, "cnf_b", 145) == {
        "confirmation_id": "cnf_b",
        "acknowledged_over_budget_total": 145,
    }


def test_second_stage_still_needs_a_real_yes() -> None:
    err = {"error": {"code": "HIGH_VALUE_ACK_REQUIRED"}}
    second = apply_result(awaiting(["high_value"]), "place_order", False, err, 2, "t")
    assert not check_place_order(
        second, {"confirmation_id": "cnf_a"}, "hmm let me think", 3
    ).allowed


def test_blocked_result_shape() -> None:
    err = policy.blocked_result()["error"]
    assert err["code"] == "USER_CONFIRMATION_REQUIRED"

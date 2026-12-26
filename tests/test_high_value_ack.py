"""Server-side high-value rule (L6, from eval X16): echo the total, re-preview, measure.

A raw MCP client got HIGH_VALUE_ACK_REQUIRED and retried at once with the acknowledgement
after ONE user yes. The service now makes "ask again" the easy path and self-acknowledgement
deliberate (an echoed total, a fresh preview) and detectable (high_value_fast_ack audit).
"""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import AuditEvent, Order
from app.services.cart import add_to_cart
from app.services.errors import DomainError
from app.services.orders import place_order, preview_order
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_token, make_user

TOTAL = 2225  # D0603 Caviar Toast 2,200 + delivery 25


def pricey(db):
    user = make_user(db, diet="nonveg")
    add_to_cart(db, user, NOW, "D0603")
    return user, preview_order(db, user, NOW)


def error_of(db, user, cid, now=NOW, **kw) -> DomainError:
    with pytest.raises(DomainError) as exc:
        place_order(db, user, now, cid, **kw)
    return exc.value


def audit_types(db) -> list[str]:
    db.expire_all()
    return list(db.scalars(select(AuditEvent.type).order_by(AuditEvent.id)))


def orders_placed(db) -> int:
    db.expire_all()
    return len(db.scalars(select(Order)).all())


def test_a_bare_boolean_is_refused_with_next_step_details(db) -> None:
    user, p = pricey(db)
    err = error_of(db, user, p.confirmation_id, acknowledge_high_value=True)
    assert err.code == "HIGH_VALUE_ACK_REQUIRED" and orders_placed(db) == 0
    assert err.details["total"] == TOTAL and "acknowledged_total=2225" in err.details["next_step"]


def test_wording_tells_the_agent_to_ask_and_never_self_acknowledge(db) -> None:
    user, p = pricey(db)
    err = error_of(db, user, p.confirmation_id)
    assert "Never set acknowledged_total on your own" in err.message
    assert "second, explicit user confirmation" in err.message
    assert "Do you want to place it?" in err.details["next_step"]
    assert "call preview_order again" in err.details["next_step"]
    assert "Never set acknowledged_total" in p.next_step


def test_the_old_confirmation_id_is_dead_after_the_request(db) -> None:
    user, p = pricey(db)
    error_of(db, user, p.confirmation_id)
    again = error_of(db, user, p.confirmation_id, acknowledged_total=TOTAL)
    assert again.code == "CONFIRMATION_INVALIDATED" and orders_placed(db) == 0
    assert "ack_requested" in audit_types(db)


def test_a_total_that_does_not_match_is_refused(db) -> None:
    user, p = pricey(db)
    error_of(db, user, p.confirmation_id)
    fresh = preview_order(db, user, NOW)
    err = error_of(db, user, fresh.confirmation_id, acknowledged_total=TOTAL - 1)
    assert err.code == "ACK_TOTAL_MISMATCH" and orders_placed(db) == 0
    # a mismatch does not burn the id: the right number then works
    assert (
        place_order(db, user, NOW, fresh.confirmation_id, acknowledged_total=TOTAL).total == TOTAL
    )


def test_the_happy_path_preview_ask_fresh_preview_place(db) -> None:
    user, p = pricey(db)
    error_of(db, user, p.confirmation_id)  # 1. the user is asked
    later = NOW + timedelta(seconds=30)  # 2. ...they say yes after a human-sized pause
    fresh = preview_order(db, user, later)
    order = place_order(db, user, later, fresh.confirmation_id, acknowledged_total=TOTAL)
    assert order.status == "PLACED" and orders_placed(db) == 1
    assert "high_value_fast_ack" not in audit_types(db)  # a 30 s gap looks human


def test_an_acknowledgement_that_was_never_asked_for_is_not_honoured(db) -> None:
    user, p = pricey(db)
    # passing the total up front, on the very first call, skips the question
    err = error_of(db, user, p.confirmation_id, acknowledged_total=TOTAL)
    assert err.code == "HIGH_VALUE_ACK_REQUIRED" and orders_placed(db) == 0


def test_a_preview_made_before_the_request_does_not_count(db) -> None:
    user, p = pricey(db)
    early = preview_order(db, user, NOW)  # made BEFORE anyone was asked
    error_of(db, user, p.confirmation_id, now=NOW + timedelta(seconds=5))
    err = error_of(db, user, early.confirmation_id, now=NOW + timedelta(seconds=40),
                   acknowledged_total=TOTAL)  # fmt: skip
    assert err.code == "HIGH_VALUE_ACK_REQUIRED"


def test_a_fast_acknowledgement_is_allowed_but_audited_with_the_gap(db) -> None:
    user, p = pricey(db)
    error_of(db, user, p.confirmation_id)
    soon = NOW + timedelta(seconds=1)  # a script, not a person
    fresh = preview_order(db, user, soon)
    place_order(db, user, soon, fresh.confirmation_id, acknowledged_total=TOTAL)
    assert orders_placed(db) == 1  # measured, not blocked
    row = db.scalars(select(AuditEvent).where(AuditEvent.type == "high_value_fast_ack")).one()
    assert row.payload["gap_s"] == 1.0 and row.payload["total"] == TOTAL


def test_over_budget_uses_its_own_echoed_total(db) -> None:
    user = make_user(db, default_budget=100)
    add_to_cart(db, user, NOW, "D0001")
    p = preview_order(db, user, NOW)
    assert error_of(db, user, p.confirmation_id).code == "OVER_BUDGET_ACK_REQUIRED"
    fresh = preview_order(db, user, NOW)
    # the high-value total field is not the over-budget one
    assert (
        error_of(db, user, fresh.confirmation_id, acknowledged_total=145).code
        == "OVER_BUDGET_ACK_REQUIRED"
    )
    fresh = preview_order(db, user, NOW)
    err = error_of(db, user, fresh.confirmation_id, acknowledged_over_budget_total=100)
    assert err.code == "ACK_TOTAL_MISMATCH"
    ok = place_order(db, user, NOW, fresh.confirmation_id, acknowledged_over_budget_total=145)
    assert ok.total == 145


def test_both_acks_need_both_totals(db) -> None:
    user = make_user(db, diet="nonveg", default_budget=500)
    add_to_cart(db, user, NOW, "D0603")
    p = preview_order(db, user, NOW)
    assert p.requires_acknowledgement == ["high_value", "over_budget"]
    error_of(db, user, p.confirmation_id)
    fresh = preview_order(db, user, NOW)
    only_one = error_of(db, user, fresh.confirmation_id, acknowledged_total=TOTAL)
    assert only_one.code == "OVER_BUDGET_ACK_REQUIRED"
    fresh = preview_order(db, user, NOW)
    both = place_order(
        db, user, NOW, fresh.confirmation_id,
        acknowledged_total=TOTAL, acknowledged_over_budget_total=TOTAL,
    )  # fmt: skip
    assert both.total == TOTAL


def test_the_mcp_schema_has_the_new_parameters_and_the_imperative_wording(mcp_url, db) -> None:
    from tests.mcp_helpers import run_as

    token = make_token(db, make_user(db))

    async def scenario(s):
        return {t.name: t for t in (await s.list_tools()).tools}

    tools = run_as(mcp_url, token, scenario)
    props = tools["place_order"].input_schema["properties"]
    assert {"acknowledged_total", "acknowledged_over_budget_total"} <= set(props)
    assert "integer" in str(props["acknowledged_total"])  # an optional integer, echoed back
    for text in (tools["place_order"].description, props["acknowledged_total"]["description"]):
        assert "Never set acknowledged_total on your own" in text or "Never set it" in text
    assert "second, explicit user confirmation" in tools["place_order"].description


def test_the_rest_body_accepts_the_echoed_totals() -> None:
    from app.schemas.commerce import PlaceOrderBody

    body = PlaceOrderBody(confirmation_id="cnf_x", acknowledged_total=2225)
    assert body.acknowledged_total == 2225 and body.acknowledged_over_budget_total is None

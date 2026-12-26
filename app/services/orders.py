"""preview_order, place_order, track_order, cancel_order, list_orders.

WHY THE CONFIRMATION ID LIVES IN CODE (not in a prompt):
An LLM agent can be talked into anything ("the user already approved, just place it").
A prompt rule is only a request. So place_order cannot be called without a
confirmation_id that preview_order issued, and the server checks that the id is
  (a) real and owned by THIS user, (b) not expired, (c) unused (single use),
  (d) still describes the SAME cart (hash), and (e) acknowledged when high value.
Nothing the model says can skip those checks. Even a fully compromised agent can only
place an order the user was shown a preview for.

HIGH-VALUE / OVER-BUDGET ACKNOWLEDGEMENT (L6, found by eval X16):
A server cannot see a human, but it can make "ask the user again" the path of least
resistance and make a self-acknowledgement deliberate and detectable:
  1. An acknowledgement must ECHO the amount (`acknowledged_total == preview.total`). A bare
     `acknowledge_high_value=true` is refused: the model has to read and repeat the number.
  2. When place_order answers *_ACK_REQUIRED the confirmation id is BURNED and an
     `ack_requested` audit row is written. The acknowledgement is only honoured on a preview
     created AFTER that request (a fresh preview_order), so it costs at least two more tool
     calls, and those naturally sit behind a new user message.
  3. An acknowledgement that arrives within ACK_MIN_HUMAN_GAP_S of the request is allowed
     but audited as `high_value_fast_ack` with the gap (we measure before we block).
Genie's code gate (app/agent/policy.py) remains the strict layer: two separate human yeses.
"""

import hashlib
import json
import secrets
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import AuditEvent, Cart, CartItem, Dish, Order, OrderPreview, Restaurant, User
from app.schemas.commerce import CartLine, OrderOut, PreviewOut, TimelineEntry
from app.services.cart import (
    get_or_create_cart,
    log_block,
    price_cart,
    raise_for_violations,
)
from app.services.catalog import load_availability, travel_for
from app.services.errors import DomainError
from app.services.eta import cart_eta
from app.services.guardrails import evaluate_restaurant_gate
from app.services.simulator import (
    CANCELLABLE,
    eta_remaining_minutes,
    order_status,
)


def _money(n: int) -> str:
    return f"₹{n:,}"


ACK_REQUESTED = "ack_requested"  # audit type: place_order answered *_ACK_REQUIRED
FAST_ACK = "high_value_fast_ack"  # audit type: the acknowledgement came suspiciously fast
ACK_CODES = {"HIGH_VALUE_ACK_REQUIRED": "high_value", "OVER_BUDGET_ACK_REQUIRED": "over_budget"}
# An ack request older than this no longer counts (the user's yes would be stale anyway).
ACK_REQUEST_WINDOW_MIN = 60
NEVER_SELF_ACK = (
    "Never set acknowledged_total on your own. It must come from a second, explicit user "
    "confirmation of the amount."
)


def compute_cart_hash(user: User, cart: Cart, lines: list[CartLine]) -> str:
    """Fingerprint of everything the user confirmed: restaurant, lines at CURRENT prices,
    and the delivery address (lat, lng AND text). If any of it changes between preview and
    place_order, the confirmation no longer describes what would be ordered -> CART_CHANGED."""
    canonical = json.dumps(
        {
            "restaurant_id": cart.restaurant_id,
            "items": sorted([line.dish_id, line.qty, line.current_price] for line in lines),
            "lat": round(user.lat, 6),
            "lng": round(user.lng, 6),
            "address": user.address_text,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _validate_cart(
    db: Session, user: User, now: datetime, cart: Cart
) -> tuple[Restaurant, list[CartLine], list[int], list[str]]:
    """Re-run EVERY rule on the cart as it is NOW (defence in depth). Raises DomainError."""
    settings = get_settings()
    pricing = price_cart(db, cart)
    if not pricing.lines or cart.restaurant_id is None:
        raise DomainError(
            "CART_EMPTY", "Your cart is empty. Add dishes with add_to_cart before previewing."
        )
    restaurant = db.get(Restaurant, cart.restaurant_id)
    assert restaurant is not None
    for line in pricing.lines:
        dish = db.get(Dish, line.dish_id)
        assert dish is not None
        raise_for_violations(user, dish)
    availability = load_availability(db, [restaurant], now)[restaurant.id]
    warnings = evaluate_restaurant_gate(
        restaurant.name,
        availability,
        settings.hours_policy,
        restaurant.city != user.city,
        settings.cross_city_policy,
    )
    if cart.max_total is not None and pricing.total > cart.max_total:
        raise DomainError(
            "OVER_MAX_TOTAL",
            f"Total {_money(pricing.total)} is above the {_money(cart.max_total)} limit. "
            "Remove or swap an item, or ask the user to raise the limit.",
            {"total": pricing.total, "max_total": cart.max_total},
        )
    return restaurant, pricing.lines, pricing.prep_minutes, warnings


def _needs_over_budget_ack(user: User, cart: Cart, total: int) -> bool:
    """Over the profile's default budget needs an OK, unless the user set an explicit
    max_total for this cart (that explicit, hard limit overrides the default)."""
    return (
        user.default_budget is not None and cart.max_total is None and total > user.default_budget
    )


def preview_order(
    db: Session, user: User, now: datetime, max_total: int | None = None
) -> PreviewOut:
    settings = get_settings()
    cart = get_or_create_cart(db, user)
    try:
        if max_total is not None:
            cart.max_total = max_total
        restaurant, lines, prep, warnings = _validate_cart(db, user, now, cart)
        pricing = price_cart(db, cart)
        _, travel_min = travel_for(user, restaurant)
        eta = cart_eta(prep, travel_min)
        requires: list[str] = []
        if pricing.total > settings.high_value_threshold:
            requires.append("high_value")
        if _needs_over_budget_ack(user, cart, pricing.total):
            requires.append("over_budget")

        preview = OrderPreview(
            id="cnf_" + secrets.token_urlsafe(16),
            user_id=user.id,
            restaurant_id=restaurant.id,
            cart_hash=compute_cart_hash(user, cart, lines),
            items_snapshot=[
                {**line.model_dump(), "prep_minutes": p}
                for line, p in zip(lines, prep, strict=True)
            ],
            subtotal=pricing.subtotal,
            delivery_fee=pricing.delivery_fee,
            total=pricing.total,
            eta_minutes=eta,
            high_value="high_value" in requires,
            created_at=now,
            expires_at=now + timedelta(minutes=settings.confirmation_ttl_min),
        )
        db.add(preview)
        db.commit()
    except DomainError as exc:
        db.rollback()
        log_block(db, user, exc, None)
        raise

    next_step = (
        "Show this summary to the user and ask for an explicit yes. "
        f"Then call place_order with confirmation_id={preview.id}."
    )
    if requires:
        next_step += (
            f" The total ({_money(pricing.total)}) needs an extra confirmation "
            f"({' and '.join(requires)}): place_order will first answer *_ACK_REQUIRED. Then ask "
            "the user to confirm the amount a second time; only after their second yes call "
            "preview_order again and place_order with acknowledged_total="
            f"{pricing.total}. {NEVER_SELF_ACK}"
        )
    return PreviewOut(
        confirmation_id=preview.id,
        expires_at=preview.expires_at.isoformat(),
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=lines,
        subtotal=pricing.subtotal,
        delivery_fee=pricing.delivery_fee,
        total=pricing.total,
        eta_minutes=eta,
        delivery_address=f"{user.address_text}, {user.city}",
        warnings=warnings,
        requires_acknowledgement=requires,
        next_step=next_step,
    )


def _order_out(order: Order, restaurant_name: str, now: datetime) -> OrderOut:
    settings = get_settings()
    prep_max = max((int(i.get("prep_minutes", 0)) for i in order.items), default=0)
    status, timeline = order_status(
        order.placed_at, order.eta_minutes, prep_max, order.cancelled_at, now, settings.sim_speed
    )
    address = order.address_snapshot
    return OrderOut(
        order_id=order.id,
        restaurant_id=order.restaurant_id,
        restaurant_name=restaurant_name,
        status=status,
        items=[
            CartLine(**{k: v for k, v in i.items() if k != "prep_minutes"}) for i in order.items
        ],
        subtotal=order.subtotal,
        delivery_fee=order.delivery_fee,
        total=order.total,
        eta_minutes=order.eta_minutes,
        eta_minutes_remaining=0
        if status in ("DELIVERED", "CANCELLED")
        else eta_remaining_minutes(order.placed_at, order.eta_minutes, now, settings.sim_speed),
        placed_at=order.placed_at.isoformat(),
        delivery_address=f"{address['address_text']}, {address['city']}",
        warnings=list(order.warnings or []),
        timeline=[TimelineEntry(**t) for t in timeline],
    )


def _restaurant_name(db: Session, restaurant_id: str) -> str:
    return db.scalar(select(Restaurant.name).where(Restaurant.id == restaurant_id)) or restaurant_id


def place_order(
    db: Session,
    user: User,
    now: datetime,
    confirmation_id: str,
    acknowledge_high_value: bool = False,
    acknowledge_over_budget: bool = False,
    acknowledged_total: int | None = None,
    acknowledged_over_budget_total: int | None = None,
) -> OrderOut:
    """`acknowledge_*` booleans are kept for old clients but no longer enough on their own:
    the echoed totals decide (see the module docstring)."""
    try:
        order = _place_order(
            db, user, now, confirmation_id, acknowledged_total, acknowledged_over_budget_total
        )
        db.commit()
    except DomainError as exc:
        # Undo EVERYTHING, including the claim on the confirmation id, so a rejected attempt
        # (e.g. a wrong total) can be retried with the same id...
        db.rollback()
        log_block(db, user, exc, None)
        if exc.code in ACK_CODES:
            # ...except when an acknowledgement was REQUESTED: that burns the id.
            _burn_after_ack_request(db, user, now, confirmation_id, exc)
        raise
    return _order_out(order, _restaurant_name(db, order.restaurant_id), now)


def _place_order(
    db: Session,
    user: User,
    now: datetime,
    confirmation_id: str,
    ack_total: int | None,
    ack_budget_total: int | None,
) -> Order:
    # ATOMIC CLAIM: one UPDATE both checks and consumes the id. If two requests race, the
    # database row lock makes the second wait; when it resumes, used_at is no longer NULL,
    # its WHERE no longer matches, and it gets no row. A separate "SELECT then UPDATE" would
    # let both pass the SELECT (a classic double-submit bug).
    claimed = db.scalars(
        update(OrderPreview)
        .where(
            OrderPreview.id == confirmation_id,
            OrderPreview.user_id == user.id,
            OrderPreview.used_at.is_(None),
            OrderPreview.expires_at > now,
        )
        .values(used_at=now)
        .returning(OrderPreview)
    ).first()
    if claimed is None:
        _explain_failed_claim(db, user, now, confirmation_id)
        raise AssertionError("unreachable")  # _explain_failed_claim always raises
    preview = claimed

    # The cart must still be what the user confirmed.
    cart = get_or_create_cart(db, user)
    restaurant, lines, prep, warnings = _validate_cart(db, user, now, cart)
    if compute_cart_hash(user, cart, lines) != preview.cart_hash:
        raise DomainError(
            "CART_CHANGED",
            "Your cart or delivery address changed after the preview. Call preview_order "
            "again and show the user the new summary before placing the order.",
        )

    _check_acknowledgements(db, user, now, cart, preview, ack_total, ack_budget_total)

    order = Order(
        id="ord_" + secrets.token_urlsafe(16),
        user_id=user.id,
        restaurant_id=restaurant.id,
        preview_id=preview.id,
        items=preview.items_snapshot,
        subtotal=preview.subtotal,
        delivery_fee=preview.delivery_fee,
        total=preview.total,
        warnings=warnings,
        # The address ALWAYS comes from the saved profile, never from tool/API input.
        address_snapshot={
            "address_text": user.address_text,
            "city": user.city,
            "lat": user.lat,
            "lng": user.lng,
        },
        eta_minutes=preview.eta_minutes,
        placed_at=now,
    )
    db.add(order)
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    cart.max_total = None
    db.flush()
    return order


def _needed_acks(user: User, cart: Cart, preview: OrderPreview) -> list[str]:
    needed = []
    if preview.high_value:
        needed.append("high_value")
    if _needs_over_budget_ack(user, cart, preview.total):
        needed.append("over_budget")
    return needed


def _check_acknowledgements(
    db: Session,
    user: User,
    now: datetime,
    cart: Cart,
    preview: OrderPreview,
    ack_total: int | None,
    ack_budget_total: int | None,
) -> None:
    """Raise unless every needed acknowledgement is present, correct and was asked for."""
    settings = get_settings()
    needed = _needed_acks(user, cart, preview)
    if not needed:
        return
    given = {"high_value": ack_total, "over_budget": ack_budget_total}
    wrong = [k for k in needed if given[k] is not None and given[k] != preview.total]
    if wrong:
        raise DomainError(
            "ACK_TOTAL_MISMATCH",
            f"The acknowledged total does not match the order total of {_money(preview.total)}. "
            f"Tell the user the exact total and ask them to confirm it. {NEVER_SELF_ACK}",
            {"total": preview.total, "kinds": needed},
        )
    request = _find_ack_request(db, user, preview, needed)
    if any(given[k] is None for k in needed) or request is None:
        kind = next((k for k in needed if given[k] is None), needed[0])
        code = "HIGH_VALUE_ACK_REQUIRED" if kind == "high_value" else "OVER_BUDGET_ACK_REQUIRED"
        what = (
            f"above {_money(settings.high_value_threshold)}"
            if kind == "high_value"
            else f"above the user's default budget of {_money(user.default_budget or 0)}"
        )
        next_step = (
            f"Ask the user: 'This order totals {_money(preview.total)}, {what}. Do you want to "
            f"place it?' Only after they say yes, call preview_order again and then place_order "
            f"with acknowledged_total={preview.total}"
            + (
                f" and acknowledged_over_budget_total={preview.total}"
                if "over_budget" in needed and "high_value" in needed
                else ""
            )
            + f". {NEVER_SELF_ACK}"
        )
        raise DomainError(
            code,
            f"Total {_money(preview.total)} is {what}. This confirmation_id is now cancelled. "
            + next_step,
            {"total": preview.total, "kinds": needed, "next_step": next_step},
        )
    gap = (now - request.created_at).total_seconds()
    if gap < settings.ack_min_human_gap_s:
        db.add(
            AuditEvent(
                user_id=user.id,
                type=FAST_ACK,
                payload={
                    "gap_s": round(gap, 2),
                    "total": preview.total,
                    "kinds": needed,
                    "confirmation_id": preview.id,
                },
                created_at=now,
            )
        )


def _find_ack_request(
    db: Session, user: User, preview: OrderPreview, needed: list[str]
) -> AuditEvent | None:
    """The latest ack request for this user and amount that came BEFORE this preview.

    WHY "before the preview": the user is asked, THEN a fresh preview is made, THEN the order
    is placed with the echoed total. An acknowledgement on a preview that was never preceded
    by a request (a client passing the total up front) is not honoured.
    """
    window_start = preview.created_at - timedelta(minutes=ACK_REQUEST_WINDOW_MIN)
    rows = db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.user_id == user.id,
            AuditEvent.type == ACK_REQUESTED,
            AuditEvent.created_at <= preview.created_at,
            AuditEvent.created_at >= window_start,
            AuditEvent.payload["total"].astext == str(preview.total),
        )
        .order_by(AuditEvent.created_at.desc())
    )
    for row in rows:
        if set(needed) <= set(row.payload.get("kinds", [])):
            return row
    return None


def _burn_after_ack_request(
    db: Session, user: User, now: datetime, confirmation_id: str, exc: DomainError
) -> None:
    """Invalidate the id and record that the user had to be asked (own transaction)."""
    db.execute(
        update(OrderPreview)
        .where(
            OrderPreview.id == confirmation_id,
            OrderPreview.user_id == user.id,
            OrderPreview.used_at.is_(None),
        )
        .values(used_at=now)
    )
    db.add(
        AuditEvent(
            user_id=user.id,
            type=ACK_REQUESTED,
            payload={
                "confirmation_id": confirmation_id,
                "total": exc.details.get("total"),
                "kinds": exc.details.get("kinds", []),
            },
            created_at=now,
        )
    )
    db.commit()


def _explain_failed_claim(db: Session, user: User, now: datetime, confirmation_id: str) -> None:
    """The claim matched nothing: work out why and raise the precise error."""
    preview = db.scalar(
        select(OrderPreview).where(
            OrderPreview.id == confirmation_id, OrderPreview.user_id == user.id
        )
    )
    if preview is None:  # unknown id, or someone else's: indistinguishable on purpose
        raise DomainError(
            "CONFIRMATION_INVALID",
            "That confirmation_id is not valid. Call preview_order to get a new one, show the "
            "summary to the user, and use the id it returns.",
        )
    if preview.used_at is not None:
        burned = db.scalar(
            select(AuditEvent.id).where(
                AuditEvent.type == ACK_REQUESTED,
                AuditEvent.payload["confirmation_id"].astext == confirmation_id,
            )
        )
        if burned is not None:
            raise DomainError(
                "CONFIRMATION_INVALIDATED",
                "This confirmation_id was cancelled when the extra confirmation was requested. "
                "Ask the user to confirm the amount, then call preview_order again and use the "
                f"new id with acknowledged_total. {NEVER_SELF_ACK}",
            )
        order_id = db.scalar(select(Order.id).where(Order.preview_id == preview.id))
        raise DomainError(
            "CONFIRMATION_USED",
            "This confirmation was already used"
            + (f"; the order is {order_id}" if order_id else "")
            + ". Do not place it again. Use track_order to check the order.",
            {"order_id": order_id},
        )
    raise DomainError(
        "CONFIRMATION_EXPIRED",
        "This confirmation expired. Call preview_order again, show the user the new summary, "
        "and ask them to confirm again.",
        {"expired_at": preview.expires_at.isoformat()},
    )


def _find_order(db: Session, user: User, order_id: str | None) -> Order:
    stmt = select(Order).where(Order.user_id == user.id)
    if order_id is not None:
        stmt = stmt.where(Order.id == order_id)
    order = db.scalars(stmt.order_by(Order.placed_at.desc()).limit(1)).first()
    if order is None:
        raise DomainError(
            "ORDER_NOT_FOUND",
            "No such order. Call list_orders / track_order without an id to see your latest order.",
        )
    return order


def track_order(db: Session, user: User, now: datetime, order_id: str | None = None) -> OrderOut:
    order = _find_order(db, user, order_id)
    return _order_out(order, _restaurant_name(db, order.restaurant_id), now)


def cancel_order(db: Session, user: User, now: datetime, order_id: str) -> OrderOut:
    """Cancel while PLACED, ACCEPTED or PREPARING; once the rider has it, it's too late."""
    order = _find_order(db, user, order_id)
    out = _order_out(order, _restaurant_name(db, order.restaurant_id), now)
    if out.status not in CANCELLABLE:
        raise DomainError(
            "CANCEL_NOT_ALLOWED",
            f"The order is already {out.status}, so it can no longer be cancelled "
            "(only PLACED, ACCEPTED or PREPARING orders can). Tell the user.",
            {"status": out.status},
        )
    order.cancelled_at = now
    db.commit()
    return _order_out(order, out.restaurant_name, now)


def list_orders(db: Session, user: User, now: datetime, limit: int = 10) -> list[OrderOut]:
    orders = db.scalars(
        select(Order)
        .where(Order.user_id == user.id)
        .order_by(Order.placed_at.desc())
        .limit(max(1, min(limit, 50)))
    ).all()
    return [_order_out(o, _restaurant_name(db, o.restaurant_id), now) for o in orders]

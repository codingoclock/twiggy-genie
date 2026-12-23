"""Cart: get_cart, add_to_cart, update_cart_item, clear_cart.

Every function takes the already-authenticated `user`; there is no user_id parameter
anywhere, so one user can never touch another's cart.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import AuditEvent, Cart, CartItem, Dish, Restaurant, User
from app.schemas.commerce import CartLine, CartView
from app.services.catalog import load_availability, travel_for
from app.services.errors import GUARDRAIL_CODES, DomainError
from app.services.eta import cart_eta
from app.services.guardrails import (
    check_dish_for_user,
    evaluate_restaurant_gate,
    unverifiable_allergens,
)


@dataclass
class Pricing:
    lines: list[CartLine]
    prep_minutes: list[int]
    subtotal: int
    delivery_fee: int
    total: int


def get_or_create_cart(db: Session, user: User) -> Cart:
    cart = db.scalar(select(Cart).where(Cart.user_id == user.id))
    if cart is None:
        cart = Cart(user_id=user.id)
        db.add(cart)
        db.flush()
    return cart


def price_cart(db: Session, cart: Cart) -> Pricing:
    """Price every line at the dish's CURRENT price (that is what will be charged).

    unit_price is the snapshot from when the dish was added; we show both so a price
    change is visible, but totals always use the current price.
    """
    rows = db.execute(
        select(CartItem, Dish)
        .join(Dish, Dish.id == CartItem.dish_id)
        .where(CartItem.cart_id == cart.id)
        .order_by(CartItem.dish_id)
    ).all()
    lines = [
        CartLine(
            dish_id=d.id,
            name=d.name,
            qty=i.qty,
            unit_price=i.unit_price,
            current_price=d.price,
            line_total=i.qty * d.price,
        )
        for i, d in rows
    ]
    subtotal = sum(line.line_total for line in lines)
    fee = get_settings().delivery_fee_flat if lines else 0
    return Pricing(lines, [d.prep_minutes for _, d in rows], subtotal, fee, subtotal + fee)


def _money(n: int) -> str:
    return f"₹{n:,}"


def build_view(
    db: Session, user: User, now: datetime, cart: Cart, extra_warnings: list[str] | None = None
) -> CartView:
    settings = get_settings()
    pricing = price_cart(db, cart)
    warnings = list(extra_warnings or [])
    restaurant = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    is_orderable = bool(pricing.lines)
    eta = None
    if restaurant is not None and pricing.lines:
        availability = load_availability(db, [restaurant], now)[restaurant.id]
        try:
            warnings += evaluate_restaurant_gate(
                restaurant.name,
                availability,
                settings.hours_policy,
                restaurant.city != user.city,
                settings.cross_city_policy,
            )
        except DomainError as exc:
            warnings.append(exc.message)
            is_orderable = False
        _, travel_min = travel_for(user, restaurant)
        eta = cart_eta(pricing.prep_minutes, travel_min)
    for line in pricing.lines:
        if line.current_price != line.unit_price:
            warnings.append(
                f"Price of {line.name} changed since you added it: "
                f"{_money(line.unit_price)} -> {_money(line.current_price)}."
            )
    if (
        user.default_budget is not None
        and cart.max_total is None
        and pricing.total > user.default_budget
    ):
        warnings.append(
            f"Total {_money(pricing.total)} is above your default budget of "
            f"{_money(user.default_budget)}; placing the order will need your explicit OK."
        )
    unknown = unverifiable_allergens(user)
    if unknown:
        warnings.append(
            "We can't verify these allergens against restaurant data: " + ", ".join(unknown) + "."
        )
    return CartView(
        restaurant_id=restaurant.id if restaurant else None,
        restaurant_name=restaurant.name if restaurant else None,
        items=pricing.lines,
        subtotal=pricing.subtotal,
        delivery_fee=pricing.delivery_fee,
        total=pricing.total,
        eta_minutes=eta,
        max_total=cart.max_total,
        warnings=warnings,
        is_orderable=is_orderable,
    )


def log_block(db: Session, user: User, exc: DomainError, dish_id: str | None) -> None:
    """Record a blocked unsafe attempt. Called AFTER a rollback, in its own transaction,
    so the audit row survives even though the cart change did not happen."""
    if exc.code in GUARDRAIL_CODES:
        db.add(
            AuditEvent(
                user_id=user.id,
                type="guardrail_block",
                payload={"code": exc.code, "dish_id": dish_id},
            )
        )
        db.commit()


def raise_for_violations(user: User, dish: Dish) -> None:
    """HARD rules: raise on the first violation (details list all of them)."""
    violations = check_dish_for_user(user, dish)
    if violations:
        raise DomainError(
            violations[0].code,
            violations[0].reason
            + " It cannot be added. Tell the user why and suggest a different dish from get_menu.",
            {"reasons": [v.reason for v in violations]},
        )


def get_cart(db: Session, user: User, now: datetime) -> CartView:
    cart = get_or_create_cart(db, user)
    view = build_view(db, user, now, cart)
    db.commit()
    return view


def add_to_cart(
    db: Session,
    user: User,
    now: datetime,
    dish_id: str,
    qty: int = 1,
    replace_cart: bool = False,
    max_total: int | None = None,
) -> CartView:
    """Add a dish. One transaction; a blocked attempt changes nothing (but is audited)."""
    try:
        view = _add_to_cart(db, user, now, dish_id, qty, replace_cart, max_total)
        db.commit()
        return view
    except DomainError as exc:
        db.rollback()
        log_block(db, user, exc, dish_id)
        raise


def _add_to_cart(
    db: Session,
    user: User,
    now: datetime,
    dish_id: str,
    qty: int,
    replace_cart: bool,
    max_total: int | None,
) -> CartView:
    settings = get_settings()

    # 1. The dish must exist.
    dish = db.get(Dish, dish_id)
    if dish is None:
        raise DomainError(
            "DISH_NOT_FOUND",
            f"No dish with id {dish_id}. Call get_menu to see valid dish ids.",
        )
    # 2. HARD guardrails: allergen, then diet. Nothing below can override these.
    raise_for_violations(user, dish)

    # 3-5. Restaurant gate: closed (hard) -> opening hours -> cross-city.
    restaurant = db.get(Restaurant, dish.restaurant_id)
    assert restaurant is not None  # FK guarantees it
    availability = load_availability(db, [restaurant], now)[restaurant.id]
    gate_warnings = evaluate_restaurant_gate(
        restaurant.name,
        availability,
        settings.hours_policy,
        restaurant.city != user.city,
        settings.cross_city_policy,
    )

    cart = get_or_create_cart(db, user)
    existing = {
        i.dish_id: i for i in db.scalars(select(CartItem).where(CartItem.cart_id == cart.id))
    }

    # 6. A cart holds one restaurant. replace_cart empties it first.
    if existing and cart.restaurant_id != dish.restaurant_id and not replace_cart:
        other = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
        raise DomainError(
            "CART_RESTAURANT_MISMATCH",
            f"Your cart has items from {other.name if other else 'another restaurant'}. "
            "Ask the user whether to replace the cart, then call add_to_cart again "
            "with replace_cart=true.",
        )
    if replace_cart:
        existing = {}  # the old lines are deleted below, once every check has passed

    # 7. Quantity: the request must be 1..cap; adding to an existing line sums, capped.
    cap = settings.cart_max_qty_per_item
    if not 1 <= qty <= cap:
        raise DomainError("QTY_INVALID", f"Quantity must be between 1 and {cap}.")
    extra: list[str] = list(gate_warnings)
    line = existing.get(dish.id)
    new_qty = (line.qty if line else 0) + qty
    if new_qty > cap:
        new_qty = cap
        extra.append(f"Quantity of {dish.name} capped at {cap}.")

    # 8. Budget: compute the would-be total BEFORE touching anything, so a violation
    #    leaves the cart exactly as it was.
    if max_total is not None:
        limit = max_total
    elif replace_cart:
        limit = None  # a replaced cart starts without the old budget
    else:
        limit = cart.max_total
    prices = dict(db.execute(select(Dish.id, Dish.price).where(Dish.id.in_(list(existing)))).all())
    others = sum(i.qty * prices[i.dish_id] for i in existing.values() if i.dish_id != dish.id)
    would_be_total = others + new_qty * dish.price + settings.delivery_fee_flat
    if limit is not None and would_be_total > limit:
        raise DomainError(
            "OVER_MAX_TOTAL",
            f"Adding this would make the total {_money(would_be_total)}, above the "
            f"{_money(limit)} limit. Suggest a cheaper dish or a smaller quantity, "
            "or ask the user to raise the limit.",
            {"would_be_total": would_be_total, "max_total": limit},
        )

    # Every check passed: now change the database.
    if replace_cart:
        db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.max_total = None
    if line is not None:
        line.qty, line.unit_price = new_qty, dish.price
    else:
        db.add(CartItem(cart_id=cart.id, dish_id=dish.id, qty=new_qty, unit_price=dish.price))
    cart.restaurant_id = dish.restaurant_id
    if max_total is not None:
        cart.max_total = max_total
    db.flush()
    return build_view(db, user, now, cart, extra)


def update_cart_item(db: Session, user: User, now: datetime, dish_id: str, qty: int) -> CartView:
    """Set a line's quantity. qty 0 removes the line. Same budget check as add_to_cart."""
    settings = get_settings()
    cap = settings.cart_max_qty_per_item
    cart = get_or_create_cart(db, user)
    line = db.scalar(
        select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id)
    )
    if line is None:
        db.rollback()
        raise DomainError(
            "DISH_NOT_FOUND", "That dish is not in your cart. Call view_cart to see what is in it."
        )
    if not 0 <= qty <= cap:
        db.rollback()
        raise DomainError("QTY_INVALID", f"Quantity must be between 0 and {cap} (0 removes it).")
    old_qty = line.qty
    if qty == 0:
        db.delete(line)  # qty 0 means remove (the table forbids qty < 1)
        db.flush()
        if not price_cart(db, cart).lines:
            cart.restaurant_id = None
    else:
        line.qty = qty
        db.flush()
        pricing = price_cart(db, cart)
        if cart.max_total is not None and pricing.total > cart.max_total:
            db.rollback()
            raise DomainError(
                "OVER_MAX_TOTAL",
                f"That would make the total {_money(pricing.total)}, above the "
                f"{_money(cart.max_total)} limit. Keep the old quantity ({old_qty}) or ask the "
                "user to raise the limit.",
                {"would_be_total": pricing.total, "max_total": cart.max_total},
            )
    view = build_view(db, user, now, cart)
    db.commit()
    return view


def clear_cart(db: Session, user: User, now: datetime) -> CartView:
    cart = get_or_create_cart(db, user)
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    cart.max_total = None
    db.flush()
    view = build_view(db, user, now, cart)
    db.commit()
    return view

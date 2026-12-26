"""G2 "your usual": what the user tends to order, worked out from their past orders.

NO NEW TABLE, NO MODEL: a preference is just a pattern in `orders`, so we compute it on read
with plain SQL. There is nothing to keep in sync and nothing to delete when an order is
cancelled. Cancelled orders (cancelled_at set) never count: the user did not get that food.

REORDER IS NOT A SHORTCUT AROUND THE RULES: it replays the old order's dishes through the
SAME add_to_cart service, so allergens, diet, closed restaurants and the cart limits all run
again with TODAY's profile and TODAY's data. A dish that is no longer safe (the user added
an allergen since) or no longer orderable comes back in `skipped` with the reason. It never
places an order: the user still sees a preview and says yes.
"""

from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AuditEvent, Order, Restaurant, User
from app.schemas.commerce import (
    LastOrderOut,
    ReorderOut,
    SkippedItem,
    UsualItem,
    UsualOut,
)
from app.services import cart as cart_service
from app.services.errors import DomainError

USUAL_WINDOW_DAYS = 90
USUAL_ITEM_LIMIT = 5


def _live_orders(user: User):
    """The user's orders that really happened (not cancelled)."""
    return select(Order).where(Order.user_id == user.id, Order.cancelled_at.is_(None))


def _restaurant_name(db: Session, restaurant_id: str) -> str:
    return db.scalar(select(Restaurant.name).where(Restaurant.id == restaurant_id)) or restaurant_id


def _items_of(orders: list[Order]) -> list[UsualItem]:
    """Dishes across `orders` (newest first), most often ordered first, with typical qty.

    Typical qty = the most common quantity; a tie goes to the most recent one (Counter keeps
    first-seen order for equal counts, and we feed it newest first).
    """
    names: dict[str, str] = {}
    quantities: dict[str, Counter[int]] = {}
    for order in orders:
        for line in order.items:
            names.setdefault(line["dish_id"], line["name"])
            quantities.setdefault(line["dish_id"], Counter())[int(line["qty"])] += 1
    items = [
        UsualItem(
            dish_id=dish_id,
            name=names[dish_id],
            qty=counts.most_common(1)[0][0],
            times_ordered=sum(counts.values()),
        )
        for dish_id, counts in quantities.items()
    ]
    items.sort(key=lambda i: (-i.times_ordered, i.name))  # sort is stable: ties keep name order
    return items


def get_usual(db: Session, user: User, now: datetime) -> UsualOut | None:
    """The user's usual restaurant and dishes, or None when they have never ordered."""
    total_orders = db.scalar(select(func.count()).select_from(_live_orders(user).subquery()))
    if not total_orders:
        return None

    last = db.scalars(_live_orders(user).order_by(Order.placed_at.desc()).limit(1)).one()
    last_out = LastOrderOut(
        order_id=last.id,
        restaurant_id=last.restaurant_id,
        restaurant_name=_restaurant_name(db, last.restaurant_id),
        items=_items_of([last]),
        total=last.total,
        placed_at=last.placed_at.isoformat(),
    )

    since = now - timedelta(days=USUAL_WINDOW_DAYS)
    # Most orders in the window; a tie goes to the restaurant ordered from most recently.
    top = db.execute(
        select(
            Order.restaurant_id, func.count().label("n"), func.max(Order.placed_at).label("last")
        )
        .where(Order.user_id == user.id, Order.cancelled_at.is_(None), Order.placed_at >= since)
        .group_by(Order.restaurant_id)
        .order_by(func.count().desc(), func.max(Order.placed_at).desc())
        .limit(1)
    ).first()
    if top is None:  # ordered before, but not in the last 90 days: no "usual", only a last order
        return UsualOut(has_usual=False, order_count=total_orders, last_order=last_out)

    there = list(
        db.scalars(
            _live_orders(user)
            .where(Order.restaurant_id == top.restaurant_id, Order.placed_at >= since)
            .order_by(Order.placed_at.desc())
        )
    )
    return UsualOut(
        has_usual=True,
        order_count=total_orders,
        usual_restaurant_id=top.restaurant_id,
        usual_restaurant_name=_restaurant_name(db, top.restaurant_id),
        usual_restaurant_orders=top.n,
        usual_items=_items_of(there)[:USUAL_ITEM_LIMIT],
        last_order=last_out,
    )


def reorder(
    db: Session,
    user: User,
    now: datetime,
    order_id: str | None = None,
    replace_cart: bool = True,
) -> ReorderOut:
    """Put a past order's dishes back in the cart, through the normal add_to_cart checks."""
    stmt = select(Order).where(Order.user_id == user.id)  # always the CALLER's orders
    if order_id is not None:
        stmt = stmt.where(Order.id == order_id)
    else:
        stmt = stmt.where(Order.cancelled_at.is_(None))  # "my last order" = one that happened
    order = db.scalars(stmt.order_by(Order.placed_at.desc()).limit(1)).first()
    if order is None:
        raise DomainError(
            "ORDER_NOT_FOUND",
            "No such order to repeat. Call list_orders to see the user's orders, or tell them "
            "they have no earlier order.",
        )

    if replace_cart:  # a reorder means "this order", not "this order on top of my cart"
        cart_service.clear_cart(db, user, now)
    skipped: list[SkippedItem] = []
    added = 0
    for line in order.items:
        try:
            cart_service.add_to_cart(db, user, now, line["dish_id"], int(line["qty"]))
            added += 1
        except DomainError as exc:  # unsafe now, closed, gone: report it, keep going
            skipped.append(
                SkippedItem(
                    dish=line["name"], dish_id=line["dish_id"], code=exc.code, reason=exc.message
                )
            )
    db.add(
        AuditEvent(
            user_id=user.id,
            type="reorder",
            payload={"order_id": order.id, "added": added, "skipped": [s.code for s in skipped]},
            created_at=now,
        )
    )
    db.commit()

    restaurant_name = _restaurant_name(db, order.restaurant_id)
    if added:
        next_step = (
            "The cart is filled. Say what was skipped and why (if anything), then call "
            "preview_order, show the summary and ask for an explicit yes. Nothing is ordered yet."
        )
    else:
        next_step = (
            "Nothing could be added. Tell the user why (see skipped) and offer to search "
            "for something similar."
        )
    return ReorderOut(
        order_id=order.id,
        restaurant_name=restaurant_name,
        cart=cart_service.get_cart(db, user, now),
        skipped=skipped,
        next_step=next_step,
    )

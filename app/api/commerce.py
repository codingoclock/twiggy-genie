"""Commerce REST endpoints: thin wrappers over app/services.

They only translate HTTP <-> service calls. No business rule lives here, and no
endpoint accepts a user id: the user always comes from the token/session.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, utc_now
from app.core.csrf import check_origin_if_cookie
from app.core.db import get_db
from app.models import User
from app.schemas.commerce import (
    AddToCartBody,
    CartView,
    MenuResponse,
    OrderOut,
    PlaceOrderBody,
    PreviewBody,
    PreviewOut,
    SearchResponse,
    SuggestionsOut,
    UpdateItemBody,
)
from app.services import cart as cart_service
from app.services import orders as order_service
from app.services import search as search_service
from app.services import suggestions as suggestion_service

router = APIRouter(tags=["commerce"])

Db = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
Now = Annotated[datetime, Depends(utc_now)]


@router.get("/api/restaurants", response_model=SearchResponse)
def search(
    db: Db,
    user: CurrentUser,
    now: Now,
    query: str | None = None,
    cuisine: str | None = None,
    dish_query: str | None = None,
    veg_only: bool | None = None,
    max_price: int | None = Query(None, ge=1),
    min_rating: float | None = Query(None, ge=0, le=5),
    max_eta_minutes: int | None = Query(None, ge=1),
    spice_min: int | None = Query(None, ge=0, le=5),
    spice_max: int | None = Query(None, ge=0, le=5),
    include_closed: bool = False,
    limit: int | None = Query(None, ge=1, le=50),
) -> SearchResponse:
    return search_service.search_restaurants(
        db, user, now, query, cuisine, dish_query, veg_only, max_price, min_rating,
        max_eta_minutes, spice_min, spice_max, include_closed, limit,
    )  # fmt: skip


@router.get("/api/restaurants/{restaurant_id}/menu", response_model=MenuResponse)
def menu(
    restaurant_id: str,
    db: Db,
    user: CurrentUser,
    now: Now,
    dish_query: str | None = None,
    veg_only: bool | None = None,
    max_price: int | None = Query(None, ge=1),
    spice_min: int | None = Query(None, ge=0, le=5),
    spice_max: int | None = Query(None, ge=0, le=5),
) -> MenuResponse:
    return search_service.get_menu(
        db, user, now, restaurant_id, dish_query, veg_only, max_price, spice_min, spice_max
    )


@router.get("/api/cart", response_model=CartView)
def view_cart(db: Db, user: CurrentUser, now: Now) -> CartView:
    return cart_service.get_cart(db, user, now)


@router.post("/api/cart/items", response_model=CartView)
def add_item(body: AddToCartBody, db: Db, user: CurrentUser, now: Now) -> CartView:
    return cart_service.add_to_cart(
        db, user, now, body.dish_id, body.qty, body.replace_cart, body.max_total
    )


@router.patch("/api/cart/items/{dish_id}", response_model=CartView)
def update_item(
    dish_id: str, body: UpdateItemBody, db: Db, user: CurrentUser, now: Now
) -> CartView:
    return cart_service.update_cart_item(db, user, now, dish_id, body.qty)


@router.delete("/api/cart", response_model=CartView)
def clear(db: Db, user: CurrentUser, now: Now) -> CartView:
    return cart_service.clear_cart(db, user, now)


@router.post("/api/orders/preview", response_model=PreviewOut)
def preview(body: PreviewBody, db: Db, user: CurrentUser, now: Now) -> PreviewOut:
    return order_service.preview_order(db, user, now, body.max_total)


@router.post("/api/orders", response_model=OrderOut)
def place(body: PlaceOrderBody, db: Db, user: CurrentUser, now: Now) -> OrderOut:
    return order_service.place_order(
        db, user, now, body.confirmation_id, body.acknowledge_high_value,
        body.acknowledge_over_budget, body.acknowledged_total,
        body.acknowledged_over_budget_total,
    )  # fmt: skip


@router.get("/api/orders", response_model=list[OrderOut])
def list_my_orders(
    db: Db, user: CurrentUser, now: Now, limit: int = Query(10, ge=1, le=50)
) -> list[OrderOut]:
    return order_service.list_orders(db, user, now, limit)


@router.get("/api/orders/{order_id}", response_model=OrderOut)
def track(order_id: str, db: Db, user: CurrentUser, now: Now) -> OrderOut:
    return order_service.track_order(db, user, now, order_id)


@router.post(
    "/api/orders/{order_id}/cancel",
    response_model=OrderOut,
    dependencies=[Depends(check_origin_if_cookie)],
)
def cancel(order_id: str, db: Db, user: CurrentUser, now: Now) -> OrderOut:
    return order_service.cancel_order(db, user, now, order_id)


@router.get("/api/suggestions", response_model=SuggestionsOut)
def suggestions(db: Db, user: CurrentUser, now: Now) -> SuggestionsOut:
    """Meal time + weather + safe top dishes. The chat page fetches this separately so a slow
    weather call can never delay the page itself."""
    return suggestion_service.get_suggestions(db, user, now)

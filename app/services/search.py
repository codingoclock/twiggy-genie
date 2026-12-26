"""search_restaurants and get_menu (read-only).

Safety is always applied: only dishes that pass check_dish_for_user count as matches,
so a search can never surface something the user can't eat.
"""

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Dish, Restaurant, User
from app.schemas.commerce import (
    BestMatch,
    DishOut,
    HiddenDish,
    MatchingDish,
    MenuResponse,
    RestaurantResult,
    SearchResponse,
)
from app.services.audit import record_injection_flags
from app.services.catalog import (
    availability_out,
    dish_eta_for,
    load_availability,
    travel_for,
    untrusted,
)
from app.services.errors import DomainError
from app.services.eta import restaurant_eta
from app.services.guardrails import check_dish_for_user, unverifiable_allergens
from app.services.hours import CLOSED_ADMIN, OPEN, is_orderable
from app.services.query_terms import normalize

MAX_LIMIT = 50
BEST_MATCH_COUNT = 3


def _best_matches(results: list[RestaurantResult]) -> list[BestMatch]:
    """The top dishes ACROSS restaurants, so one search is enough to act on.

    WHY: per-restaurant lists made the model compare restaurants and search again "for
    more options" (L4.1 trace: 3 searches before the first add_to_cart). Order: orderable
    restaurants first, then dish rating, then ETA, price, id (stable). Every dish here
    already passed check_dish_for_user, so best_matches is safe-only by construction.
    """
    pairs = [(r, d) for r in results for d in r.matching_dishes]
    pairs.sort(
        key=lambda p: (not p[0].orderable, -p[1].rating, p[1].eta_minutes, p[1].price, p[1].id)
    )
    return [
        BestMatch(
            dish_id=d.id,
            name=d.name,
            restaurant_id=r.id,
            restaurant=r.name,
            price=d.price,
            eta_minutes=d.eta_minutes,
            spice_level=d.spice_level,
            veg_type=d.veg_type,
            orderable=r.orderable,
        )
        for r, d in pairs[:BEST_MATCH_COUNT]
    ]


def _unverifiable_warning(user: User) -> list[str]:
    unknown = unverifiable_allergens(user)
    if not unknown:
        return []
    return [
        "We can't verify these allergens against restaurant data: "
        + ", ".join(unknown)
        + ". Please check with the restaurant."
    ]


def _dish_filters(
    stmt: Any,
    dish_query: str | None,
    veg_only: bool | None,
    max_price: int | None,
    spice_min: int | None,
    spice_max: int | None,
    jain_only: bool = False,
) -> Any:
    """SQL-level dish filters (safety is applied afterwards in Python)."""
    if dish_query:
        stmt = stmt.where(func.lower(Dish.name).contains(dish_query.lower(), autoescape=True))
    if veg_only:
        stmt = stmt.where(Dish.veg_type == "veg")
    if jain_only:
        stmt = stmt.where(Dish.jain_friendly.is_(True))
    if max_price is not None:
        stmt = stmt.where(Dish.price <= max_price)
    if spice_min is not None:
        stmt = stmt.where(Dish.spice_level >= spice_min)
    if spice_max is not None:
        stmt = stmt.where(Dish.spice_level <= spice_max)
    return stmt


def _search_once(
    db: Session,
    user: User,
    now: datetime,
    query: str | None,
    cuisine: str | None,
    dish_query: str | None,
    veg_only: bool | None,
    max_price: int | None,
    min_rating: float | None,
    max_eta_minutes: int | None,
    spice_min: int | None,
    spice_max: int | None,
    include_closed: bool,
    limit: int | None,
    jain_only: bool,
) -> SearchResponse:
    """One search with already-cleaned inputs (see search_restaurants for the public one)."""
    settings = get_settings()
    limit = max(1, min(limit or settings.search_default_limit, MAX_LIMIT))
    policy = settings.hours_policy

    # City filter is ALWAYS on: results must be deliverable to the user.
    stmt = select(Restaurant).where(Restaurant.city == user.city)
    if cuisine:
        # Match the cuisine FIELD, never the name: names are misleading
        # (a restaurant called "Dosa Junction 7" can serve Desserts).
        stmt = stmt.where(func.lower(Restaurant.cuisine).contains(cuisine.lower(), autoescape=True))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    restaurants = list(db.scalars(stmt.order_by(Restaurant.id)))
    ids = [r.id for r in restaurants]

    dishes_by_rest: dict[str, list[Dish]] = defaultdict(list)
    dish_stmt = _dish_filters(
        select(Dish).where(Dish.restaurant_id.in_(ids)),
        dish_query,
        veg_only,
        max_price,
        spice_min,
        spice_max,
        jain_only,
    )
    for d in db.scalars(dish_stmt.order_by(Dish.id)):
        dishes_by_rest[d.restaurant_id].append(d)
    prep_by_rest: dict[str, list[int]] = defaultdict(list)
    for rid, prep in db.execute(
        select(Dish.restaurant_id, Dish.prep_minutes).where(Dish.restaurant_id.in_(ids))
    ):
        prep_by_rest[rid].append(prep)

    availability = load_availability(db, restaurants, now)
    q = query.lower() if query else None
    results: list[tuple[tuple[Any, ...], RestaurantResult]] = []

    for r in restaurants:
        avail = availability[r.id]
        orderable = is_orderable(avail, policy)
        if not include_closed and (
            avail.state == CLOSED_ADMIN or (policy == "strict" and avail.state != OPEN)
        ):
            continue
        if not prep_by_rest[r.id]:
            continue
        km, travel_min = travel_for(user, r)

        pool = dishes_by_rest[r.id]
        if max_eta_minutes is not None:
            pool = [d for d in pool if dish_eta_for(d, travel_min) <= max_eta_minutes]
        if q and q not in r.name.lower() and q not in r.cuisine.lower():
            pool = [d for d in pool if q in d.name.lower()]  # matched through its dishes only
        safe = [d for d in pool if not check_dish_for_user(user, d)]
        if not safe:
            continue

        top = sorted(
            safe, key=lambda d: (-float(d.rating), dish_eta_for(d, travel_min), d.price, d.id)
        )[:3]
        matching = [
            MatchingDish(
                id=d.id,
                name=d.name,
                price=d.price,
                veg_type=d.veg_type,
                spice_level=d.spice_level,
                rating=float(d.rating),
                eta_minutes=dish_eta_for(d, travel_min),
            )
            for d in top
        ]
        warnings = [] if avail.state == OPEN else [avail.reason]
        result = RestaurantResult(
            id=r.id,
            name=r.name,
            cuisine=r.cuisine,
            rating=float(r.rating),
            price_band=r.price_band,
            availability=availability_out(avail),
            orderable=orderable,
            eta_minutes=restaurant_eta(prep_by_rest[r.id], travel_min),
            distance_km=round(km, 2),
            safe_dish_count=len(safe),
            hidden_unsafe_count=len(pool) - len(safe),
            matching_dishes=matching,
            description=untrusted(r.description),
            warnings=warnings,
        )
        # Rank: orderable first, then best matching dish rating, then restaurant rating, then id.
        key = (not orderable, -matching[0].rating, -result.rating, r.id)
        results.append((key, result))

    results.sort(key=lambda kv: kv[0])
    applied = {
        k: v
        for k, v in {
            "city": user.city,
            "query": query,
            "cuisine": cuisine,
            "dish_query": dish_query,
            "veg_only": veg_only,
            "max_price": max_price,
            "min_rating": min_rating,
            "max_eta_minutes": max_eta_minutes,
            "spice_min": spice_min,
            "spice_max": spice_max,
            "jain_only": jain_only or None,
            "include_closed": include_closed,
            "limit": limit,
        }.items()
        if v is not None
    }
    returned = [r for _, r in results[:limit]]
    # Audit (once per restaurant per day) any description the injection scanner cleaned.
    record_injection_flags(
        db, user, [r.id for r in returned if r.description.injection_flagged], now
    )
    return SearchResponse(
        restaurants=returned,
        best_matches=_best_matches([r for _, r in results]),
        total_matches=len(results),
        applied_filters=applied,
        warnings=_unverifiable_warning(user),
    )


FILTER_NAMES = (
    "cuisine", "veg_only", "max_price", "min_rating", "max_eta_minutes",
    "spice_min", "spice_max", "jain_only",
)  # fmt: skip


def _relaxed_search(
    db: Session,
    user: User,
    now: datetime,
    query: str | None,
    dish_query: str | None,
    args: dict[str, Any],
) -> SearchResponse | None:
    """Keep the TEXT, drop the optional filters. None if that still finds nothing.

    WHY: a model once sent veg_only=true for an EGGETARIAN user asking for "egg biryani";
    the dish exists in the city but not together with that filter, and "nothing matches"
    sent the user away empty-handed (L5 eval X09). The user's diet and allergens are never
    relaxed: they are applied inside _search_once for every call.
    """
    dropped = [k for k in FILTER_NAMES if args.get(k)]
    if not dropped:
        return None
    loosened: dict[str, Any] = {**args, **{k: None for k in FILTER_NAMES}, "jain_only": False}
    wider = _search_once(db, user, now, query=query, dish_query=dish_query, **loosened)
    if wider.total_matches == 0:
        return None
    wider.best_matches = []  # these ignore a filter the user may have asked for
    wider.notes = [
        f"'{query or dish_query}' exists in {user.city}, but not together with these filters: "
        f"{', '.join(dropped)}. The results below IGNORE them (diet and allergies still apply). "
        "Offer one only if it still suits the user, or search once more with fewer filters."
    ]
    wider.applied_filters = {**wider.applied_filters, "ignored_filters": dropped}
    return wider


def _other_city_notes(db: Session, user: User, query: str) -> list[str]:
    """If the restaurant name matches nothing in the user's city but exists elsewhere, say so.

    WHY: search is city-filtered, so "order from Dosa House 41" (a Pune restaurant) used to look
    like "no such restaurant". The user deserves the true reason: it exists, but we only deliver
    inside their city (L5 eval X14).
    """
    needle = query.lower()
    name_match = func.lower(Restaurant.name).contains(needle, autoescape=True)
    local = db.scalar(
        select(func.count()).select_from(Restaurant).where(name_match, Restaurant.city == user.city)
    )
    if local:
        return []
    other = db.execute(
        select(Restaurant.id, Restaurant.name, Restaurant.city)
        .where(name_match, Restaurant.city != user.city)
        .order_by(Restaurant.id)
        .limit(3)
    ).all()
    if not other:
        return []
    found = "; ".join(f"{name} ({rid}) is in {city}" for rid, name, city in other)
    return [
        f"No restaurant named like '{query}' in {user.city}. {found}. "
        "Ordering across cities is not supported."
    ]


def search_restaurants(
    db: Session,
    user: User,
    now: datetime,
    query: str | None = None,
    cuisine: str | None = None,
    dish_query: str | None = None,
    veg_only: bool | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    spice_min: int | None = None,
    spice_max: int | None = None,
    include_closed: bool = False,
    limit: int | None = None,
) -> SearchResponse:
    """Search with forgiving text: clean it, run it, and if the TEXT was the only problem,
    say so and show what the other filters match.

    1. query/dish_query are cleaned by query_terms.normalize ("spicy vegetarian" becomes
       spice_min=3 + veg_only, no text filter). Words can only tighten, never loosen.
    2. If the cleaned text matches nothing but the other filters do, return those results
       with a note, so a model that guessed a bad word still gets something useful.
    3. applied_filters shows the cleaned text and the filters derived from it.
    """
    n = normalize(query, dish_query, veg_only, spice_min, spice_max, cuisine, max_eta_minutes)
    args: dict[str, Any] = {
        "cuisine": n.cuisine,
        "veg_only": n.veg_only,
        "max_price": max_price,
        "min_rating": min_rating,
        "max_eta_minutes": n.max_eta_minutes,
        "spice_min": n.spice_min,
        "spice_max": n.spice_max,
        "include_closed": include_closed,
        "limit": limit,
        "jain_only": n.jain_only,
    }
    result = _search_once(db, user, now, query=n.query, dish_query=n.dish_query, **args)
    typed = n.query or n.dish_query
    if result.total_matches == 0 and typed:
        relaxed = _relaxed_search(db, user, now, n.query, n.dish_query, args)
        if relaxed is not None:
            result = relaxed
            typed = None  # the text DID match once the filters were relaxed: no further fallback
    if result.total_matches == 0 and typed:
        wider = _search_once(db, user, now, query=None, dish_query=None, **args)
        if wider.total_matches:
            wider.notes = [
                f"No dish in {user.city} matches '{typed}' for this user (diet, allergens and "
                "filters applied). The restaurants below are only the closest by your other "
                "filters, NOT matches: do not search again with other spellings. Tell the user "
                "and offer one of them, or ask what they would like instead."
            ]
            wider.best_matches = []  # nothing matched the text, so nothing is "best"
            result = wider
            result.applied_filters = {
                **result.applied_filters,
                "ignored_text": typed,
            }
    if n.query:
        result.notes = [*result.notes, *_other_city_notes(db, user, n.query)]
    if n.derived:
        result.applied_filters = {**result.applied_filters, "derived_from_text": n.derived}
    return result


def get_menu(
    db: Session,
    user: User,
    now: datetime,
    restaurant_id: str,
    dish_query: str | None = None,
    veg_only: bool | None = None,
    max_price: int | None = None,
    spice_min: int | None = None,
    spice_max: int | None = None,
) -> MenuResponse:
    """The menu of ANY restaurant (read-only, even another city or a closed one).

    Unsafe dishes are listed in hidden_for_your_safety with a reason but WITHOUT ids:
    an agent can explain "Prawn Curry contains shellfish" but cannot add it to a cart.
    """
    settings = get_settings()
    n = normalize(None, dish_query, veg_only, spice_min, spice_max)
    dish_query, veg_only, spice_min, spice_max = n.dish_query, n.veg_only, n.spice_min, n.spice_max
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise DomainError(
            "RESTAURANT_NOT_FOUND",
            f"No restaurant with id {restaurant_id}. Call search_restaurants to find valid ids.",
        )
    avail = load_availability(db, [restaurant], now)[restaurant.id]
    km, travel_min = travel_for(user, restaurant)
    all_prep = list(
        db.scalars(select(Dish.prep_minutes).where(Dish.restaurant_id == restaurant.id))
    )
    notes: list[str] = []

    def load(text: str | None) -> list[Dish]:
        stmt = _dish_filters(
            select(Dish).where(Dish.restaurant_id == restaurant.id),
            text,
            veg_only,
            max_price,
            spice_min,
            spice_max,
            n.jain_only,
        )
        return list(db.scalars(stmt.order_by(Dish.id)))

    dishes = load(dish_query)
    if not dishes and dish_query:
        dishes = load(None)  # the text was the problem, not the other filters
        if dishes:
            notes.append(
                f"No dish names matched '{dish_query}'; showing other matches for your filters."
            )
    safe: list[DishOut] = []
    hidden: list[HiddenDish] = []
    for d in dishes:
        violations = check_dish_for_user(user, d)
        if violations:
            hidden.append(HiddenDish(name=d.name, reason=" ".join(v.reason for v in violations)))
        else:
            safe.append(
                DishOut(
                    id=d.id,
                    name=d.name,
                    price=d.price,
                    veg_type=d.veg_type,
                    jain_friendly=d.jain_friendly,
                    spice_level=d.spice_level,
                    allergens=list(d.allergens),
                    rating=float(d.rating),
                    prep_minutes=d.prep_minutes,
                    eta_minutes=dish_eta_for(d, travel_min),
                )
            )
    cross_city = restaurant.city != user.city
    warnings = _unverifiable_warning(user)
    if avail.state != OPEN:
        warnings.append(avail.reason)
    if cross_city:
        warnings.append(
            f"{restaurant.name} is in {restaurant.city}, not your city ({user.city})."
            + (
                " Ordering across cities is blocked."
                if settings.cross_city_policy == "strict"
                else ""
            )
        )
    description = untrusted(restaurant.description)
    if description.injection_flagged:
        record_injection_flags(db, user, [restaurant.id], now)
    return MenuResponse(
        restaurant_id=restaurant.id,
        name=restaurant.name,
        cuisine=restaurant.cuisine,
        city=restaurant.city,
        rating=float(restaurant.rating),
        availability=availability_out(avail),
        orderable=is_orderable(avail, settings.hours_policy)
        and not (cross_city and settings.cross_city_policy == "strict"),
        cross_city=cross_city,
        distance_km=round(km, 2),
        eta_minutes=restaurant_eta(all_prep, travel_min) if all_prep else travel_min,
        description=description,
        dishes=safe,
        hidden_for_your_safety=hidden,
        hidden_count=len(hidden),
        warnings=warnings,
        notes=notes,
        applied_filters={
            k: v
            for k, v in {
                "dish_query": dish_query,
                "veg_only": veg_only,
                "max_price": max_price,
                "spice_min": spice_min,
                "spice_max": spice_max,
                "jain_only": n.jain_only or None,
                "derived_from_text": n.derived or None,
            }.items()
            if v is not None
        },
    )

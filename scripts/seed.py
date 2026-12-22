"""Idempotent seed: cities, restaurants, dishes, opening hours, demo users.

Run:  uv run python scripts/seed.py
Safe to run any number of times: everything is an upsert, and restaurant_hours
is deleted and re-inserted in the same transaction.

SECURITY: data/restaurants.json has prompt-injection text in `description`.
We treat it purely as data: stored in a column, never interpreted, never printed.
"""

import json
import sys
from pathlib import Path

# `python scripts/x.py` puts scripts/ on sys.path, not the repo root.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pydantic import BaseModel, Field  # noqa: E402
from sqlalchemy import Engine, create_engine, delete, func, select, text  # noqa: E402
from sqlalchemy.dialects.postgresql import insert  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.models import City, Dish, Restaurant, RestaurantHours, User  # noqa: E402
from app.services.allergens import CANONICAL  # noqa: E402
from app.services.hours import parse_open_hours  # noqa: E402

DATA_DIR = ROOT / "data"


class RestaurantRow(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    price_band: int = Field(ge=1, le=4)


class DishRow(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)  # 0 = not spicy (dataset reality)
    allergens: list[str]
    price: int = Field(gt=0)
    prep_minutes: int = Field(gt=0)
    rating: float


DEMO_USERS = [
    ("demo.veg@twiggy.test", "Demo Veg", "Bengaluru", "veg", ["peanut"], 300),
    ("demo.jain@twiggy.test", "Demo Jain", "Mumbai", "jain", ["gluten"], 400),
    ("demo.nonveg@twiggy.test", "Demo Nonveg", "Chennai", "nonveg", ["shellfish"], 600),
]


def load_and_validate() -> tuple[list[RestaurantRow], list[DishRow]]:
    """Read the JSON files and abort with a clear message if anything is off."""
    restaurants = [
        RestaurantRow(**r) for r in json.loads((DATA_DIR / "restaurants.json").read_text())
    ]
    dishes = [DishRow(**d) for d in json.loads((DATA_DIR / "dishes.json").read_text())]

    problems: list[str] = []
    if len(restaurants) != 120:
        problems.append(f"expected 120 restaurants, got {len(restaurants)}")
    if len(dishes) != 3000:
        problems.append(f"expected 3000 dishes, got {len(dishes)}")
    restaurant_ids = {r.id for r in restaurants}
    if len(restaurant_ids) != len(restaurants):
        problems.append("duplicate restaurant ids")
    if len({d.id for d in dishes}) != len(dishes):
        problems.append("duplicate dish ids")
    if any(d.restaurant_id not in restaurant_ids for d in dishes):
        problems.append("a dish points at an unknown restaurant")
    bad = {a for d in dishes for a in d.allergens} - CANONICAL
    if bad:
        problems.append(f"non-canonical allergens in dataset: {sorted(bad)}")
    for r in restaurants:
        parse_open_hours(r.open_hours)  # raises ValueError on a bad format
    if problems:
        raise SystemExit("SEED ABORTED: " + "; ".join(problems))
    return restaurants, dishes


def city_centroids(restaurants: list[RestaurantRow]) -> dict[str, tuple[float, float]]:
    """Mean lat/lng of each city's restaurants.

    WHY computed, not hard-coded: it is guaranteed to sit inside the area the
    data covers, so every restaurant in the city is a plausible distance away.
    """
    groups: dict[str, list[RestaurantRow]] = {}
    for r in restaurants:
        groups.setdefault(r.city, []).append(r)
    return {
        city: (sum(x.lat for x in rows) / len(rows), sum(x.lng for x in rows) / len(rows))
        for city, rows in groups.items()
    }


def seed_catalog(session: Session, restaurants: list[RestaurantRow], dishes: list[DishRow]) -> None:
    centroids = city_centroids(restaurants)
    city_rows = [{"name": c, "lat": lat, "lng": lng} for c, (lat, lng) in centroids.items()]
    stmt = insert(City).values(city_rows)
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=["name"], set_={"lat": stmt.excluded.lat, "lng": stmt.excluded.lng}
        )
    )

    r_rows = [r.model_dump() for r in restaurants]
    stmt = insert(Restaurant).values(r_rows)
    update_cols = {k: stmt.excluded[k] for k in r_rows[0] if k != "id"}
    session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols))

    # Dishes: 3000 rows, inserted in chunks to keep each statement small.
    for i in range(0, len(dishes), 500):
        chunk = [d.model_dump() for d in dishes[i : i + 500]]
        stmt = insert(Dish).values(chunk)
        update_cols = {k: stmt.excluded[k] for k in chunk[0] if k != "id"}
        session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols))

    # Hours are derived data: wipe and rebuild so edits to open_hours always win.
    session.execute(delete(RestaurantHours))
    hour_rows = [
        {
            "restaurant_id": r.id,
            "day_of_week": w.day_of_week,
            "open_minute": w.open_minute,
            "close_minute": w.close_minute,
        }
        for r in restaurants
        for w in parse_open_hours(r.open_hours)
    ]
    session.execute(insert(RestaurantHours).values(hour_rows))


def seed_demo_users(session: Session, password: str) -> int:
    centroids = {c.name: (c.lat, c.lng) for c in session.scalars(select(City))}
    pw_hash = hash_password(password)
    for email, name, city, diet, allergens, budget in DEMO_USERS:
        lat, lng = centroids[city]
        values = {
            "email": email,
            "password_hash": pw_hash,
            "name": name,
            "city": city,
            "address_text": f"{city} city centre (demo)",
            "lat": lat,
            "lng": lng,
            "diet": diet,
            "allergens": allergens,
            "default_budget": budget,
            "is_demo_user": True,
        }
        stmt = insert(User).values(**values)
        update_cols = {k: stmt.excluded[k] for k in values if k != "email"}
        session.execute(stmt.on_conflict_do_update(index_elements=["email"], set_=update_cols))
    return len(DEMO_USERS)


def print_summary(session: Session) -> None:
    def count(table: str) -> int:
        return session.execute(text(f"select count(*) from {table}")).scalar_one()  # noqa: S608

    print("--- seed summary ---")
    for table in ("cities", "restaurants", "dishes", "restaurant_hours"):
        print(f"{table}: {count(table)}")
    demo = session.scalar(select(func.count()).select_from(User).where(User.is_demo_user))
    print(f"demo users: {demo}")
    closed = session.scalars(
        select(Restaurant.id).where(Restaurant.is_open.is_(False)).order_by(Restaurant.id)
    ).all()
    print(f"closed restaurants ({len(closed)}): {', '.join(closed)}")
    overnight = session.execute(
        text(
            "select count(distinct restaurant_id) from restaurant_hours "
            "where open_minute = 0 and close_minute < 1440"
        )
    ).scalar_one()
    print(f"overnight restaurants: {overnight}")
    for c in session.scalars(select(City).order_by(City.name)):
        print(f"centroid {c.name}: {c.lat:.5f}, {c.lng:.5f}")


def run(engine: Engine) -> None:
    restaurants, dishes = load_and_validate()
    settings = get_settings()
    with Session(engine) as session, session.begin():
        seed_catalog(session, restaurants, dishes)
        if settings.demo_user_password:
            seed_demo_users(session, settings.demo_user_password)
        else:
            print("WARNING: DEMO_USER_PASSWORD is not set; skipping demo users")
    with Session(engine) as session:
        print_summary(session)


if __name__ == "__main__":
    # Direct host: a bulk transaction suits a real connection better than PgBouncer.
    run(create_engine(get_settings().migration_database_url, poolclass=NullPool))

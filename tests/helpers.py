"""Small helpers shared by DB tests."""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import User
from app.services.tokens import create_token

SIGNUP_FORM = {
    "email": "asha@example.com",
    "password": "correct-horse",
    "name": "Asha",
    "city": "Bengaluru",
    "address_text": "12 MG Road",
    "diet": "veg",
    "allergens": ["peanut"],
    "default_budget": "300",
}


def make_user(
    db: Session,
    email: str = "u@example.com",
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    default_budget: int | None = None,
) -> User:
    """A user at the city centre (Bengaluru 12.97, 77.59; anything else uses Mumbai's)."""
    lat, lng = (12.97, 77.59) if city == "Bengaluru" else (19.06, 72.88)
    user = User(
        id=uuid.uuid4(),
        email=email,
        password_hash=None,
        name="T",
        city=city,
        address_text="12 Test Street",
        lat=lat,
        lng=lng,
        diet=diet,
        allergens=allergens or [],
        default_budget=default_budget,
    )
    db.add(user)
    db.commit()
    return user


def make_token(db: Session, user: User, expires_in: timedelta | None = timedelta(days=1)) -> str:
    now = datetime.now(UTC)
    plain, _ = create_token(db, user.id, "t", now, now + expires_in if expires_in else None)
    db.commit()
    return plain


def signup(client: TestClient, **overrides: object):
    form = {**SIGNUP_FORM, **overrides}
    return client.post("/signup", data=form, follow_redirects=False)

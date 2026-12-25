"""Create a brand-new eval user plus a bearer token for it.

ONE function used by two callers: the public `POST /api/eval/token` endpoint (the graders'
door) and our own eval harness (evals/run_evals.py). WHY shared: the harness must test the
same user the graders get, built by the same code, not a look-alike made by hand.
"""

import uuid
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import AuditEvent, City, User
from app.services.allergens import normalize_allergens
from app.services.cities import normalize_city
from app.services.diet import normalize_diet
from app.services.tokens import create_token


def create_eval_user(
    db: Session,
    diet: str,
    allergens: list[str],
    city: str,
    budget: int | None,
    now: datetime,
    ip_hash: str | None = None,
    issued_event: str = "eval_token_issued",
) -> tuple[User, str]:
    """Add the user, a token and the audit rows to the session (the CALLER commits).

    Raises ValueError for an unknown diet or city, so callers can turn it into a 422.
    """
    settings = get_settings()
    diet_name = normalize_diet(diet)
    city_name = normalize_city(city)
    canonical, unknown = normalize_allergens(allergens)

    city_row = db.get(City, city_name)
    assert city_row is not None  # seeded; normalize_city only returns the 6 known names

    user = User(
        id=uuid.uuid4(),
        email=f"eval+{uuid.uuid4()}@twiggy.test",
        password_hash=None,
        name="Eval User",
        city=city_name,
        address_text=f"{city_name} city centre (eval)",
        lat=city_row.lat,
        lng=city_row.lng,
        diet=diet_name,
        # Canonical allergens plus unknown ones (lowercased) so nothing the grader said is lost.
        allergens=canonical + unknown,
        default_budget=budget,
        is_eval_user=True,
    )
    db.add(user)
    db.flush()
    plain, _ = create_token(
        db,
        user.id,
        "eval",
        now,
        expires_at=now + timedelta(hours=settings.eval_token_ttl_hours),
    )
    db.add(AuditEvent(user_id=user.id, type=issued_event, payload={}, ip_hash=ip_hash))
    if unknown:
        db.add(
            AuditEvent(user_id=user.id, type="eval_unknown_allergen", payload={"values": unknown})
        )
    return user, plain

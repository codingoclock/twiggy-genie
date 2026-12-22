"""POST /api/eval/token: the graders' entry point (contract is frozen).

Creates a brand-new eval user per call and returns {"token": "..."} usable as the
MCP bearer token. Public endpoint, so it is rate limited per IP.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import hash_ip
from app.models import AuditEvent, City, User
from app.services.allergens import normalize_allergens
from app.services.cities import normalize_city
from app.services.diet import normalize_diet
from app.services.tokens import create_token

router = APIRouter()

ISSUED_EVENT = "eval_token_issued"


class EvalTokenRequest(BaseModel):
    # Extra fields are ignored (pydantic default): graders may send more than we need.
    diet: str
    allergens: list[str] = Field(default_factory=list)
    city: str
    budget: int | None = Field(default=None, ge=0)


def client_ip(request: Request) -> str:
    """Vercel puts the real client IP first in x-forwarded-for; locally use the socket."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.post("/api/eval/token")
def create_eval_token(
    body: EvalTokenRequest, request: Request, db: Annotated[Session, Depends(get_db)]
) -> dict[str, str]:
    settings = get_settings()
    now = datetime.now(UTC)

    try:
        diet = normalize_diet(body.diet)
        city_name = normalize_city(body.city)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    canonical, unknown = normalize_allergens(body.allergens)

    # Rate limit counted from the database, NOT memory: on serverless each request
    # may run on a different instance, so an in-process counter would be useless.
    ip_hash = hash_ip(client_ip(request))
    recent = db.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(
            AuditEvent.type == ISSUED_EVENT,
            AuditEvent.ip_hash == ip_hash,
            AuditEvent.created_at > now - timedelta(minutes=1),
        )
    )
    if (recent or 0) >= settings.eval_token_rate_limit_per_min:
        raise HTTPException(
            status_code=429, detail="Too many requests", headers={"Retry-After": "60"}
        )

    city = db.get(City, city_name)
    assert city is not None  # seeded; normalize_city only returns the 6 known names

    user = User(
        id=uuid.uuid4(),
        email=f"eval+{uuid.uuid4()}@twiggy.test",
        password_hash=None,
        name="Eval User",
        city=city_name,
        address_text=f"{city_name} city centre (eval)",
        lat=city.lat,
        lng=city.lng,
        diet=diet,
        # Canonical allergens plus unknown ones (lowercased) so nothing the grader said is lost.
        allergens=canonical + unknown,
        default_budget=body.budget,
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
    db.add(AuditEvent(user_id=user.id, type=ISSUED_EVENT, payload={}, ip_hash=ip_hash))
    if unknown:
        db.add(
            AuditEvent(user_id=user.id, type="eval_unknown_allergen", payload={"values": unknown})
        )
    db.commit()  # user + token + audit rows land together or not at all
    return {"token": plain}

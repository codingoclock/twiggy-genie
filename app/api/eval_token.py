"""POST /api/eval/token: the graders' entry point (contract is frozen).

Creates a brand-new eval user per call and returns {"token": "..."} usable as the
MCP bearer token. Public endpoint, so it is rate limited per IP.
"""

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import clock
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import hash_ip
from app.models import AuditEvent
from app.services.cities import normalize_city
from app.services.diet import normalize_diet
from app.services.eval_users import create_eval_user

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
    now = clock.now()

    try:
        diet = normalize_diet(body.diet)
        city_name = normalize_city(body.city)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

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

    _, plain = create_eval_user(
        db, diet, body.allergens, city_name, body.budget, now, ip_hash=ip_hash
    )
    db.commit()  # user + token + audit rows land together or not at all
    return {"token": plain}

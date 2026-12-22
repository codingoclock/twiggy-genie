"""GET /api/me: the caller's own profile (never hashes)."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import get_current_user
from app.models import User

router = APIRouter()


@router.get("/api/me")
def me(user: Annotated[User, Depends(get_current_user)]) -> dict:
    return {
        "id": str(user.id),
        "email": user.email,
        "name": user.name,
        "city": user.city,
        "diet": user.diet,
        "allergens": list(user.allergens),
        "default_budget": user.default_budget,
        "is_eval_user": user.is_eval_user,
    }

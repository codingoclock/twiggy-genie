"""Who is calling? Identity comes ONLY from a bearer token or a session cookie.

Endpoints and MCP tools never accept a user_id from the request body or query.
Every failure returns the same generic 401 so callers can't tell WHY it failed.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import verify_session
from app.models import User
from app.services.tokens import find_user_for_token


def utc_now() -> datetime:
    return datetime.now(UTC)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return None


def get_user_from_bearer(request: Request, db: Annotated[Session, Depends(get_db)]) -> User:
    token = _bearer_token(request)
    user = find_user_for_token(db, token, utc_now()) if token else None
    if user is None:
        raise _unauthorized()
    return user


def session_user_or_none(request: Request, db: Session) -> User | None:
    cookie = request.cookies.get(get_settings().session_cookie_name)
    user_id = verify_session(cookie) if cookie else None
    if user_id is None:
        return None
    try:
        return db.get(User, uuid.UUID(user_id))
    except ValueError:
        return None


def get_user_from_session(request: Request, db: Annotated[Session, Depends(get_db)]) -> User:
    user = session_user_or_none(request, db)
    if user is None:
        raise _unauthorized()
    return user


def get_current_user(request: Request, db: Annotated[Session, Depends(get_db)]) -> User:
    """Bearer first (API/MCP clients), then the session cookie (browser).

    If an Authorization header is present it decides alone: a bad token must not
    silently fall back to a cookie.
    """
    if request.headers.get("authorization"):
        return get_user_from_bearer(request, db)
    return get_user_from_session(request, db)

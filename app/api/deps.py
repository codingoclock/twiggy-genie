"""Who is calling? Identity comes ONLY from a bearer token or a session cookie.

Endpoints and MCP tools never accept a user_id from the request body or query.
Every failure returns the same generic 401 so callers can't tell WHY it failed.
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core import clock
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import verify_session
from app.models import User
from app.services.tokens import authenticate_bearer


def utc_now() -> datetime:
    return clock.now()


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_user_from_bearer(request: Request, db: Annotated[Session, Depends(get_db)]) -> User:
    """REST door. The MCP door (app/mcp/auth.py) calls the same authenticate_bearer."""
    user = authenticate_bearer(db, request.headers.get("authorization"), utc_now())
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

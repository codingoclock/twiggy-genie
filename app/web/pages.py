"""Browser pages: signup, login, logout, profile (+ MCP token management).

All state-changing routes check Origin (see app/core/csrf.py). Login errors are
always the same generic message.
"""

import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import session_user_or_none, utc_now
from app.core.config import get_settings
from app.core.csrf import check_origin
from app.core.db import get_db
from app.core.security import (
    MAX_PASSWORD_BYTES,
    dummy_password_hash,
    hash_password,
    sign_session,
    verify_password,
)
from app.models import City, User
from app.services.allergens import CANONICAL
from app.services.cities import CITIES
from app.services.profile import EMAIL_RE, parse_profile
from app.services.tokens import create_token, list_tokens, revoke_token
from app.web.templating import demo_context, templates

router = APIRouter()
Db = Annotated[Session, Depends(get_db)]

MCP_TOKEN_DAYS = 90
LOGIN_ERROR = "Invalid email or password"


def _form_context(**extra: object) -> dict[str, object]:
    return {"cities": CITIES, "allergen_choices": sorted(CANONICAL), **extra}


def _set_session_cookie(response: Response, user_id: uuid.UUID) -> None:
    settings = get_settings()
    response.set_cookie(
        settings.session_cookie_name,
        sign_session(str(user_id)),
        max_age=settings.session_max_age_hours * 3600,
        httponly=True,  # JavaScript can't read it, so XSS can't steal it
        samesite="lax",
        secure=settings.app_env == "production",
        path="/",
    )


def _centroid(db: Session, city: str) -> City:
    row = db.get(City, city)
    assert row is not None  # normalize_city only returns seeded cities
    return row


@router.get("/signup", response_class=HTMLResponse)
def signup_form(request: Request) -> Response:
    return templates.TemplateResponse(request, "signup.html", _form_context(form={}))


@router.post("/signup", dependencies=[Depends(check_origin)])
def signup(
    request: Request,
    db: Db,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    name: Annotated[str, Form()] = "",
    city: Annotated[str, Form()] = "",
    address_text: Annotated[str, Form()] = "",
    diet: Annotated[str, Form()] = "",
    allergens: Annotated[list[str] | None, Form()] = None,
    default_budget: Annotated[str, Form()] = "",
) -> Response:
    form = {
        "email": email,
        "name": name,
        "city": city,
        "address_text": address_text,
        "diet": diet,
        "allergens": allergens or [],
        "default_budget": default_budget,
    }

    def fail(message: str) -> Response:
        return templates.TemplateResponse(
            request, "signup.html", _form_context(form=form, error=message), status_code=400
        )

    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        return fail("Enter a valid email address")
    if len(password) < 8:
        return fail("Password must be at least 8 characters")
    if len(password.encode()) > MAX_PASSWORD_BYTES:
        return fail("Password must be at most 72 bytes")
    try:
        profile = parse_profile(name, city, address_text, diet, allergens or [], default_budget)
    except ValueError as exc:
        return fail(str(exc))

    centre = _centroid(db, profile.city)
    user = User(
        email=email,
        password_hash=hash_password(password),
        name=profile.name,
        city=profile.city,
        address_text=profile.address_text,
        lat=centre.lat,
        lng=centre.lng,
        diet=profile.diet,
        allergens=profile.allergens,
        default_budget=profile.default_budget,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return fail("That email is already registered")
    response = RedirectResponse("/profile", status_code=303)
    _set_session_cookie(response, user.id)
    return response


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request) -> Response:
    return templates.TemplateResponse(request, "login.html", demo_context())


@router.post("/login", dependencies=[Depends(check_origin)])
def login(
    request: Request,
    db: Db,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
) -> Response:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is not None and user.password_hash:
        ok = verify_password(password, user.password_hash)
    else:
        # Unknown email (or an eval user with no password): still run a bcrypt check so
        # the response takes the same time. Otherwise timing reveals which emails exist.
        verify_password(password, dummy_password_hash())
        ok = False
    if not ok or user is None:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": LOGIN_ERROR, "email": email, **demo_context()},
            status_code=401,
        )
    response = RedirectResponse("/chat", status_code=303)
    _set_session_cookie(response, user.id)
    return response


@router.post("/logout", dependencies=[Depends(check_origin)])
def logout() -> Response:
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(get_settings().session_cookie_name, path="/")
    return response


def _profile_page(request: Request, db: Session, user: User, **extra: object) -> Response:
    base = get_settings().public_base_url.rstrip("/")
    context = _form_context(
        user=user,
        tokens=list_tokens(db, user.id),
        mcp_url=f"{base}/mcp",
        **extra,
    )
    return templates.TemplateResponse(request, "profile.html", context)


@router.get("/profile", response_class=HTMLResponse)
def profile(request: Request, db: Db) -> Response:
    user = session_user_or_none(request, db)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return _profile_page(request, db, user)


@router.post("/profile", dependencies=[Depends(check_origin)])
def update_profile(
    request: Request,
    db: Db,
    name: Annotated[str, Form()] = "",
    city: Annotated[str, Form()] = "",
    address_text: Annotated[str, Form()] = "",
    diet: Annotated[str, Form()] = "",
    allergens: Annotated[list[str] | None, Form()] = None,
    default_budget: Annotated[str, Form()] = "",
) -> Response:
    user = session_user_or_none(request, db)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        data = parse_profile(name, city, address_text, diet, allergens or [], default_budget)
    except ValueError as exc:
        return _profile_page(request, db, user, error=str(exc))
    centre = _centroid(db, data.city)
    user.name, user.address_text, user.diet = data.name, data.address_text, data.diet
    user.allergens, user.default_budget = data.allergens, data.default_budget
    # lat/lng always follow the city centroid (we store no street-level coordinates).
    user.city, user.lat, user.lng = data.city, centre.lat, centre.lng
    db.commit()
    return _profile_page(request, db, user, message="Profile saved")


@router.post("/profile/tokens", dependencies=[Depends(check_origin)])
def new_token(request: Request, db: Db, label: Annotated[str, Form()] = "") -> Response:
    user = session_user_or_none(request, db)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    now = utc_now()
    plain, _ = create_token(
        db, user.id, label.strip()[:60] or "MCP token", now, now + timedelta(days=MCP_TOKEN_DAYS)
    )
    db.commit()
    # Rendered directly (not redirected) so the plain token is shown exactly once.
    return _profile_page(request, db, user, new_token=plain)


@router.post("/profile/tokens/{token_id}/revoke", dependencies=[Depends(check_origin)])
def revoke(request: Request, token_id: uuid.UUID, db: Db) -> Response:
    user = session_user_or_none(request, db)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    # 404 (not 403) when the token is someone else's: don't confirm that the id exists.
    if not revoke_token(db, user.id, token_id, utc_now()):
        raise HTTPException(status_code=404, detail="Not found")
    return RedirectResponse("/profile", status_code=303)

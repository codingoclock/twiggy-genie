"""CSRF defence for form POSTs: an Origin/Referer check on top of SameSite=Lax cookies.

WHY: a malicious site can make the browser POST to us with the user's cookie.
SameSite=Lax already stops cross-site POSTs in modern browsers; the Origin check
is a second layer for browsers/cases where it doesn't. Browsers always send
Origin (or at least Referer) on cross-site form POSTs, and an attacker's page
cannot forge it. A POST with neither header is rejected.
NOT applied to bearer-token APIs (no cookie, so nothing to forge) or /api/eval/token.
"""

from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.core.config import get_settings


def _origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def check_origin(request: Request) -> None:
    """FastAPI dependency for state-changing form routes."""
    settings = get_settings()
    sent = request.headers.get("origin") or _origin_of(request.headers.get("referer", ""))
    if not sent:
        raise HTTPException(status_code=403, detail="Forbidden")
    allowed = _origin_of(settings.public_base_url)
    if sent == allowed:
        return
    if settings.app_env != "production" and urlsplit(sent).hostname in ("localhost", "127.0.0.1"):
        return
    raise HTTPException(status_code=403, detail="Forbidden")


def check_origin_if_cookie(request: Request) -> None:
    """Origin check only for COOKIE-authenticated calls.

    A bearer token is not sent automatically by browsers, so a forged cross-site request
    cannot carry it (nothing to defend). A cookie IS sent automatically, so a request that
    authenticates by cookie must pass the Origin check. Used on endpoints that serve both
    API clients (bearer) and the chat page (cookie), like cancel.
    """
    if request.headers.get("authorization"):
        return
    check_origin(request)

"""One shared Jinja2Templates instance, plus the nav's "is someone logged in?" check."""

from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.core.config import get_settings
from app.core.security import verify_session

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def is_logged_in(request: Request) -> bool:
    """True if the request carries a valid signed session cookie.

    WHY no database lookup: this only chooses which nav links to show (and where "/"
    redirects). Every page that shows user data still loads the user and checks properly.
    """
    cookie = request.cookies.get(get_settings().session_cookie_name)
    return bool(cookie and verify_session(cookie))


templates.env.globals["is_logged_in"] = is_logged_in

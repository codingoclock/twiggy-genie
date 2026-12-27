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


# The three sandbox accounts shown on the landing and login pages (created by scripts/seed.py).
DEMO_ACCOUNTS = (
    ("demo.veg@twiggy.test", "Veg · Bengaluru · peanut allergy · ₹300 budget"),
    ("demo.jain@twiggy.test", "Jain · Mumbai · gluten allergy · ₹400 budget"),
    ("demo.nonveg@twiggy.test", "Non-veg · Chennai · shellfish allergy · ₹600 budget"),
)


def demo_context() -> dict[str, object]:
    """What the landing and login pages need to show the demo accounts.

    WHY the password comes from the environment at request time: it is public by design (a
    sandbox password), but it must not sit in any source or template file, so a reviewer
    cannot mistake it for a leaked secret. Blank means "see the README" and no login buttons.
    """
    settings = get_settings()
    return {
        "demo_accounts": DEMO_ACCOUNTS,
        "demo_password": settings.public_demo_password,
        "base_url": settings.public_base_url.rstrip("/"),
        "mcp_url": settings.public_base_url.rstrip("/") + "/mcp",
        "github": GITHUB,
    }


GITHUB = "https://github.com/codingoclock/twiggy-genie"
templates.env.globals["is_logged_in"] = is_logged_in

"""The landing page, the login helper, and the rule that the demo password is never in source."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import hash_password
from tests.helpers import make_user

EMAILS = ("demo.veg@twiggy.test", "demo.jain@twiggy.test", "demo.nonveg@twiggy.test")
SANDBOX = "sandbox-pass-123"  # a made-up test value, not the real demo password
TOOLS = (
    "search_restaurants get_menu add_to_cart view_cart preview_order place_order track_order "
    "cancel_order update_cart_item clear_cart get_profile list_orders get_usual reorder "
    "get_suggestions"
).split()


def test_the_landing_page_has_the_demo_accounts_and_the_mcp_quickstart(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    for email in EMAILS:
        assert email in page.text
    assert "Connect any MCP client" in page.text
    assert get_settings().public_base_url.rstrip("/") + "/mcp" in page.text
    assert "/api/eval/token" in page.text
    for tool in TOOLS:
        assert tool in page.text
    assert "coming soon" not in page.text.lower()
    assert "Try Genie (demo login)" in page.text and "View on GitHub" in page.text


def test_with_a_public_password_the_buttons_and_password_render(client, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "public_demo_password", SANDBOX)
    page = client.get("/")
    assert SANDBOX in page.text
    assert page.text.count("Log in as this user") == 3
    assert 'action="/login"' in page.text


def test_without_a_public_password_it_points_to_the_readme(client, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "public_demo_password", "")
    page = client.get("/")
    assert "see the README" in page.text
    assert "Log in as this user" not in page.text


def test_the_password_is_html_escaped(client, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "public_demo_password", "<script>alert(1)</script>")
    page = client.get("/")
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;" in page.text


def test_the_landing_form_logs_the_demo_user_in(db_client, db, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "public_demo_password", SANDBOX)
    user = make_user(db, email=EMAILS[0])
    user.password_hash = hash_password(SANDBOX)
    user.is_demo_user = True
    db.commit()
    page = db_client.get("/")
    pattern = (
        r'<input type="hidden" name="email" value="(' + re.escape(EMAILS[0]) + r')" />\s*'
        r'<input type="hidden" name="password" value="([^"]+)" />'
    )
    form = re.search(pattern, page.text)
    assert form, "the first demo row has a login form"
    r = db_client.post(
        "/login", data={"email": form.group(1), "password": form.group(2)}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/chat"


def test_a_logged_in_user_is_still_redirected_to_chat(logged_in) -> None:
    r = logged_in.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/chat"


def test_the_login_page_has_the_demo_box(client, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "public_demo_password", SANDBOX)
    page = client.get("/login")
    assert all(email in page.text for email in EMAILS)
    assert SANDBOX in page.text and 'id="fill-demo"' in page.text
    assert "/static/demo.js" in page.text
    monkeypatch.setattr(get_settings(), "public_demo_password", "")
    page = client.get("/login")
    assert "see the README" in page.text and 'id="fill-demo"' not in page.text


def test_a_wrong_password_still_gets_the_generic_error(db_client, db) -> None:
    make_user(db, email=EMAILS[0])
    r = db_client.post("/login", data={"email": EMAILS[0], "password": "nope"})
    assert r.status_code == 401 and "Invalid email or password" in r.text
    assert EMAILS[1] in r.text  # the demo box is still there


def test_the_new_scripts_never_use_innerhtml() -> None:
    for name in ("demo.js", "app.js"):
        source = Path("app/web/static/" + name).read_text()
        assert "innerHTML" not in source and "insertAdjacentHTML" not in source, name


def test_the_demo_password_is_only_in_the_readme() -> None:
    """The real demo password may appear in README.md and nowhere in source, templates,
    scripts or tests: the pages read PUBLIC_DEMO_PASSWORD from the environment at runtime."""
    readme = Path("README.md").read_text()
    password = re.search(r"\| demo\.veg@twiggy\.test \| `([^`]+)` \|", readme).group(1)
    assert len(password) >= 6
    for root in ("app", "scripts", "tests", "evals", "migrations", "data"):
        for path in Path(root).rglob("*"):
            if path.suffix in {".py", ".html", ".js", ".css", ".json", ".md", ".txt", ".yaml"}:
                assert password not in path.read_text(errors="ignore"), str(path)
    for name in (".env.example", "ARCHITECTURE.md", "vercel.json"):
        assert password not in Path(name).read_text(), name


@pytest.mark.parametrize("name", ["index.html", "login.html"])
def test_templates_do_not_mark_anything_safe(name: str) -> None:
    assert "|safe" not in Path("app/web/templates/" + name).read_text()

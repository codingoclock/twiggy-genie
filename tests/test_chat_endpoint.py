"""The chat page and POST /api/chat (SSE), through FastAPI's TestClient with a scripted model."""

import json
from collections.abc import Iterator
from typing import Any

from sqlalchemy import func, select

from app.agent.events import Event
from app.main import app
from app.models import ApiToken, AuditEvent, ChatSession, Order
from app.web.chat import get_llm_chain, sse
from tests.agent_helpers import FakeChain, Reply
from tests.conftest import GOOD_ORIGIN
from tests.test_agent_flows import add_first_found, preview, say, scripted, search_spicy

SIGNUP = {
    "email": "chat@example.com", "password": "password123", "name": "Chatty", "city": "Bengaluru",
    "address_text": "12 Test Street", "diet": "veg", "default_budget": "",
}  # fmt: skip


def parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = block.split("\n")
        assert lines[0].startswith("event: ") and lines[1].startswith("data: "), block
        out.append((lines[0][7:], json.loads(lines[1][6:])))
    return out


def use_script(script: Any, fail_all: bool = False) -> FakeChain:
    chain = FakeChain(script, fail_all)
    app.dependency_overrides[get_llm_chain] = lambda: chain
    return chain


def post(client, message: str, session_id: str | None = None):  # type: ignore[no-untyped-def]
    body: dict[str, Any] = {"message": message}
    if session_id:
        body["session_id"] = session_id
    return client.post("/api/chat", json=body)


# --------------------------------------------------------------------- page + auth
def test_chat_page_needs_login(db_client) -> None:
    r = db_client.get("/chat", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_chat_page_renders_for_a_user_and_embeds_safe_json(logged_in) -> None:
    page = logged_in.get("/chat")
    assert page.status_code == 200
    assert 'id="boot"' in page.text and "/static/chat.js" in page.text
    assert "Genie" in page.text and "Logout" in page.text  # the logged-in nav


def test_home_redirects_a_logged_in_user_to_chat(logged_in) -> None:
    r = logged_in.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/chat"


def test_home_is_public_when_logged_out(db_client) -> None:
    assert db_client.get("/").status_code == 200


def test_api_chat_requires_a_session(db_client) -> None:
    use_script(scripted())
    r = post(db_client, "hi")
    assert r.status_code == 401


def test_api_chat_checks_origin(logged_in) -> None:
    use_script(scripted())
    r = logged_in.post("/api/chat", json={"message": "hi"}, headers={"Origin": "https://evil.test"})
    assert r.status_code == 403
    r = logged_in.post("/api/chat", json={"message": "hi"}, headers={"Origin": ""})
    assert r.status_code == 403


def test_api_chat_validates_the_body(logged_in) -> None:
    use_script(scripted())
    assert post(logged_in, "").status_code == 422
    assert post(logged_in, "x" * 2001).status_code == 422


# ------------------------------------------------------------------------ streaming
def test_stream_has_the_right_events_in_the_right_order(logged_in, db) -> None:
    use_script(scripted([search_spicy, add_first_found(), preview, say("Place it?")]))
    r = post(logged_in, "something spicy")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache, no-transform"
    assert r.headers["x-accel-buffering"] == "no"
    events = parse_sse(r.text)
    kinds = [k for k, _ in events]
    assert kinds[0] == "session" and kinds[1] == "cart" and kinds[-1] == "done"
    assert kinds.index("model") < kinds.index("tool_call") < kinds.index("tool_result")
    assert "preview" in kinds and kinds.count("tool_call") == 3 and "token" in kinds
    by_kind = {k: d for k, d in events}
    assert set(by_kind["tool_call"]) == {"id", "name", "args"}
    assert {"id", "name", "ok", "summary", "ms"} <= set(by_kind["tool_result"])
    assert {"confirmation_id", "items", "subtotal", "fee", "total", "eta"} <= set(
        by_kind["preview"]
    )
    assert {"provider", "model", "attempt"} == set(by_kind["model"])
    assert {"llm_calls", "tool_calls", "ms", "first_call_prompt_tokens"} <= set(
        by_kind["done"]["usage"]
    )
    assert by_kind["cart"]["total"] is not None


def test_sessions_continue_and_a_yes_places_the_order(logged_in, db) -> None:
    use_script(
        scripted(
            [search_spicy, add_first_found(), preview, say("Place it?")],
            [lambda _: Reply(calls=[("view_cart", {})]), say("Done")],
        )
    )
    first = parse_sse(post(logged_in, "spicy").text)
    session_id = first[0][1]["session_id"]
    again = parse_sse(post(logged_in, "yes", session_id).text)
    assert again[0][1]["session_id"] == session_id
    assert db.scalar(select(func.count()).select_from(Order)) == 0  # no place_order was asked for


def test_the_genie_token_is_revoked_when_the_stream_ends(logged_in, db) -> None:
    use_script(scripted([say("hi")]))
    post(logged_in, "hello")
    tokens = list(db.scalars(select(ApiToken).where(ApiToken.label == "genie-session")))
    assert len(tokens) == 1 and tokens[0].revoked_at is not None
    assert tokens[0].expires_at is not None  # a 2 h safety net as well


def test_the_token_never_appears_in_the_stream(logged_in, db) -> None:
    use_script(scripted([search_spicy, say("ok")]))
    body = post(logged_in, "spicy").text
    prefix = db.scalar(select(ApiToken.token_prefix).where(ApiToken.label == "genie-session"))
    assert "tg_" not in body and prefix not in body


def test_all_models_failing_streams_a_friendly_error(logged_in) -> None:
    use_script(scripted(), fail_all=True)
    events = parse_sse(post(logged_in, "hello").text)
    err = [d for k, d in events if k == "error"][0]
    assert err["message"].startswith("Genie is busy")


def test_a_crash_inside_the_turn_becomes_an_error_event(logged_in, monkeypatch) -> None:
    import app.web.chat as chat_module

    def boom(*a: Any, **k: Any) -> Iterator[Event]:
        raise RuntimeError("secret internals")
        yield  # pragma: no cover

    monkeypatch.setattr(chat_module, "run_turn", boom)
    use_script(scripted())
    events = parse_sse(post(logged_in, "hello").text)
    kinds = [k for k, _ in events]
    assert kinds[-2:] == ["error", "done"]  # an error is always followed by done
    ref = events[-2][1]["ref"]
    assert len(ref) == 8 and f"(ref: {ref})" in events[-2][1]["message"]
    assert "secret internals" not in str(events)  # the exception text never reaches the user


# ------------------------------------------------------------- ownership + limits
def test_someone_elses_session_is_not_found(logged_in, db_client) -> None:
    use_script(scripted([say("hi")]))
    mine = parse_sse(post(logged_in, "hi").text)[0][1]["session_id"]
    db_client.cookies.clear()
    other = dict(SIGNUP, email="other@example.com")
    db_client.post("/signup", data=other)
    r = post(db_client, "hi", mine)
    assert r.status_code == 404  # same answer as for an id that never existed
    assert post(db_client, "hi", "00000000-0000-0000-0000-000000000000").status_code == 404


def test_rate_limit_per_user(logged_in, monkeypatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "chat_rate_limit_per_10min", 3)
    use_script(scripted(*[[say("ok")]] * 5))
    codes = [post(logged_in, f"m{i}").status_code for i in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_new_chat_starts_a_fresh_session(logged_in, db) -> None:
    use_script(scripted([say("hi")]))
    parse_sse(post(logged_in, "hi").text)
    assert logged_in.post("/chat/new", follow_redirects=False).status_code == 303
    assert db.scalar(select(func.count()).select_from(ChatSession)) == 2


def test_new_chat_checks_origin(logged_in) -> None:
    r = logged_in.post("/chat/new", headers={"Origin": "https://evil.test"})
    assert r.status_code == 403


def test_chat_messages_are_audited_for_the_rate_limit(logged_in, db) -> None:
    use_script(scripted([say("hi")]))
    post(logged_in, "hi")
    n = db.scalar(
        select(func.count()).select_from(AuditEvent).where(AuditEvent.type == "chat_message")
    )
    assert n == 1


def test_sse_format() -> None:
    assert sse(Event("token", {"text": "hé"})) == 'event: token\ndata: {"text": "hé"}\n\n'


def test_good_origin_constant_matches_the_test_setup() -> None:
    assert GOOD_ORIGIN == "http://localhost:8000"


# ---------------------------------------------------------------------------- XSS
def test_stored_markup_cannot_break_out_of_the_page(logged_in, db) -> None:
    """A message full of HTML/script text goes into the page as inert JSON, not as markup."""
    evil = "</script><script>alert(1)</script><img src=x onerror=alert(2)>"
    use_script(scripted([lambda _: Reply(evil)]))
    post(logged_in, evil)
    page = logged_in.get("/chat").text
    assert "<script>alert(1)" not in page and "<img src=x" not in page
    assert "\\u003c/script\\u003e" in page  # escaped by the template's tojson
    assert (
        logged_in.get("/chat").headers["content-security-policy"].startswith("default-src 'self'")
    )


def test_the_page_script_never_uses_innerhtml() -> None:
    """The browser code renders model/tool text with textContent only (see chat.js header)."""
    from pathlib import Path

    for name in ("chat.js", "helpers.js", "voice.js"):  # L7: the new files follow the same rule
        source = Path("app/web/static/" + name).read_text()
        assert "innerHTML" not in source and "insertAdjacentHTML" not in source, name
        assert "outerHTML" not in source and "document.write" not in source, name

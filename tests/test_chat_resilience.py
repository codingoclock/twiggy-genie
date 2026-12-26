"""L4.1: a chat stream must never end silently, must finish before the platform kills it,
must reuse ONE MCP session per turn, and must replay history correctly across providers."""

import json
import time
from typing import Any

import openai  # noqa: E402
import pytest
from sqlalchemy import select

from app.agent import policy, store
from app.agent.genie import DEADLINE_MESSAGE
from app.agent.llm import LLMChain, parse_chain
from app.core.config import get_settings
from app.main import app
from app.mcp.server import mcp_asgi_app
from app.models import Cart
from app.web import chat as chat_module
from tests.agent_helpers import FakeChain, Reply, make_chat, names
from tests.helpers import make_user
from tests.test_agent_flows import (
    add_first_found,
    preview,
    say,
    scripted,
    search_spicy,
)
from tests.test_agent_llm import FakeClient, chunk, delta, reply, status_error
from tests.test_chat_endpoint import parse_sse, post, use_script


# ------------------------------------------------------ the stream always ends with done
def crash(*_a: Any, **_k: Any) -> Any:
    raise RuntimeError("secret internals")


STAGES = {
    "tool_list_fails": lambda mp: mp.setattr(
        "app.agent.mcp_client.McpToolClient.list_tools", crash
    ),
    "llm_chain_crashes": lambda mp: None,  # handled by a crashing script below
    "message_store_fails": lambda mp: mp.setattr("app.agent.store.add_message", crash),
    "state_save_fails": lambda mp: mp.setattr("app.agent.store.save_state", crash),
    "whole_turn_crashes": lambda mp: mp.setattr(chat_module, "run_turn", crash),
    "mcp_session_cannot_open": lambda mp: mp.setattr(
        "app.agent.mcp_client.McpToolClient._start", crash
    ),
}


@pytest.mark.parametrize("stage", sorted(STAGES))
def test_stream_always_ends_with_done_even_when_a_stage_crashes(
    stage: str,
    logged_in,
    monkeypatch,
) -> None:
    def crashing_script(messages: list, step: int) -> Reply:
        raise RuntimeError("secret internals")

    STAGES[stage](monkeypatch)
    use_script(crashing_script if stage == "llm_chain_crashes" else scripted([search_spicy]))
    r = post(logged_in, "something spicy")
    assert r.status_code == 200
    events = parse_sse(r.text)
    kinds = [k for k, _ in events]
    assert kinds[-1] == "done", kinds
    assert "error" in kinds, kinds
    assert "secret internals" not in r.text  # never leak exception text to the user


def test_all_models_failing_also_ends_with_done(logged_in) -> None:
    use_script(scripted(), fail_all=True)
    kinds = [k for k, _ in parse_sse(post(logged_in, "hi").text)]
    assert kinds[-2:] == ["error", "done"]


def test_the_session_event_carries_the_request_ref(logged_in) -> None:
    use_script(scripted([say("hi")]))
    first = parse_sse(post(logged_in, "hi").text)[0]
    assert first[0] == "session" and len(first[1]["ref"]) == 8


def test_token_is_revoked_even_when_the_turn_crashes(logged_in, db, monkeypatch) -> None:
    from app.models import ApiToken

    monkeypatch.setattr(chat_module, "run_turn", crash)
    use_script(scripted())
    post(logged_in, "hi")
    row = db.scalar(select(ApiToken).where(ApiToken.label == "genie-session"))
    assert row is not None and row.revoked_at is not None


# ------------------------------------------------------------------------ heartbeat
def test_a_busy_agent_sends_heartbeat_pings(logged_in, monkeypatch) -> None:
    monkeypatch.setattr(chat_module, "HEARTBEAT_S", 0.05)

    def slow(messages: list, step: int) -> Reply:
        time.sleep(0.4)  # a slow model call
        return Reply("finally")

    use_script(slow)
    body = post(logged_in, "hi").text
    assert body.count(": ping") >= 3
    assert body.rstrip().endswith("}")  # and the stream still ends with the final event
    events = parse_sse("\n\n".join(b for b in body.strip().split("\n\n") if not b.startswith(":")))
    assert events[-1][0] == "done"


# -------------------------------------------------------------------------- deadline
def test_deadline_already_passed_stops_before_any_llm_call(db, agent_env, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "chat_turn_deadline_s", 0)
    chat = make_chat(db, make_user(db), scripted([search_spicy]))
    events = chat.say("something spicy")
    assert chat.chain.calls == []  # no model was called
    assert names(events, "token")[0]["text"] == DEADLINE_MESSAGE
    assert events[-1].name == "done"


def test_deadline_mid_turn_skips_tools_and_still_finishes(db, agent_env, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "chat_turn_deadline_s", 0.15)

    def slow_add(messages: list) -> Reply:
        time.sleep(0.3)  # the model is slow, then asks for a cart change
        return Reply(calls=[("add_to_cart", {"dish_id": "D0007"})])

    chat = make_chat(db, make_user(db), scripted([slow_add, say("never reached")]))
    events = chat.say("add the curry")
    result = names(events, "tool_result")[0]
    assert result["ok"] is False and result["error_code"] == "TURN_DEADLINE"
    assert db.scalar(select(Cart.restaurant_id)) is None  # the add did NOT run
    assert names(events, "token")[-1]["text"] == DEADLINE_MESSAGE
    assert events[-1].name == "done"


# -------------------------------------------------------- one MCP session per turn
class CountingApp:
    """ASGI wrapper that records the JSON-RPC method of every request to /mcp."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.methods: list[str] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        try:
            self.methods.append(json.loads(body)["method"])
        except Exception:
            self.methods.append(scope["method"])
        sent = False

        async def replay() -> Any:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.inner(scope, replay, send)


def test_one_mcp_session_per_turn(db, agent_env) -> None:
    counter = CountingApp(mcp_asgi_app)
    chat = make_chat(
        db, make_user(db),
        scripted([search_spicy, add_first_found(), preview, say("Place it?")]),
        mcp_app=counter,
    )  # fmt: skip
    chat.say("something spicy")
    assert counter.methods.count("initialize") == 1  # was one per operation: 7 before
    assert counter.methods.count("tools/list") == 1
    # get_profile + view_cart at the start, then the 3 tools the model asked for.
    assert counter.methods.count("tools/call") == 5
    assert counter.methods.count("notifications/initialized") == 1


def test_the_mcp_session_thread_is_closed_after_the_turn(db, agent_env) -> None:
    import threading

    chat = make_chat(db, make_user(db), scripted([say("hi")]))
    chat.say("hello")
    assert not [t for t in threading.enumerate() if t.name == "mcp-session"]


# ------------------------------------------ history replay across providers (3 turns)
def tool_call_stream(name: str, args: str, signature: str | None) -> Any:
    extra = {"google": {"thought_signature": signature}} if signature else None

    def make() -> Any:
        yield chunk(calls=[delta(0, "call_a", name, args, extra=extra)])

    return make


def text_stream(text: str) -> Any:
    def make() -> Any:
        yield chunk(text)

    return make


def sent_tool_calls(request: dict) -> list[dict]:
    return [c for m in request["messages"] for c in m.get("tool_calls", [])]


def test_history_replays_the_gemini_signature_only_to_gemini(db, agent_env) -> None:
    gemini = FakeClient(
        tool_call_stream("view_cart", "{}", "SIG123"),  # turn 1, step 1: a tool call + signature
        text_stream("Your cart is empty."),             # turn 1, step 2
        status_error(openai.RateLimitError, 429),        # turn 2: Gemini is rate limited...
        text_stream("Back on Gemini."),                  # turn 3
    )  # fmt: skip
    groq = FakeClient(reply("Answered by Groq."))  # ...so Groq answers turn 2
    chain = LLMChain(parse_chain("gemini:g,groq:q"), {"gemini": gemini, "groq": groq})
    chat = make_chat(db, make_user(db), chain=chain)

    first = chat.say("what is in my cart?")
    assert names(first, "done")[0]["usage"]["llm_calls"] == 2
    second = chat.say("and now?")
    assert names(second, "done")[0]["usage"]["model"] == "groq:q"  # the mid-chat fallback
    third = chat.say("thanks")
    assert names(third, "done")[0]["usage"]["model"] == "gemini:g"

    # Turn 1 step 2 (to Gemini): the stored tool call carries the signature back.
    assert (
        sent_tool_calls(gemini.requests[1])[0]["extra_content"]["google"]["thought_signature"]
        == "SIG123"
    )
    # Turn 2's failed attempt at Gemini replayed it as well...
    assert sent_tool_calls(gemini.requests[2])[0].get("extra_content")
    # ...but Groq (a different provider) never receives the unknown field.
    groq_calls = sent_tool_calls(groq.requests[0])
    assert groq_calls and all("extra_content" not in c for c in groq_calls)
    # Turn 3 replays the history, signature included, to Gemini again.
    assert (
        sent_tool_calls(gemini.requests[3])[0]["extra_content"]["google"]["thought_signature"]
        == "SIG123"
    )
    # The history Gemini saw on turn 3 includes the answers of all earlier turns.
    texts = [m.get("content") for m in gemini.requests[3]["messages"]]
    assert "Answered by Groq." in texts and "Your cart is empty." in texts


# ----------------------------------------------------------------- budget carry-over
@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Something aromic under 500", 500),
        ("under ₹500", 500),
        ("below Rs. 350 please", 350),
        ("my budget is 400", 400),
        ("budget of rs 1,200", 1200),
        ("within 300 rupees", 300),
        ("at most 250", 250),
        ("500 rupees max", 500),
        ("300 tak", 300),  # L7: Hinglish "tak" after a number is a limit ("30 minute tak" is not)
        ("something like biryani", None),
        ("2 biryanis", None),
        ("arrives in 30 min", None),
    ],
)
def test_stated_budget_parsing(text: str, amount: int | None) -> None:
    got = policy.stated_budget(text)
    assert got == amount or (amount is None and got is None)


def test_a_stated_budget_becomes_max_total_even_if_the_model_forgets(db, agent_env) -> None:
    user = make_user(db)
    chat = make_chat(
        db, user,
        scripted([search_spicy, add_first_found(), preview, say("Place it?")]),
    )  # fmt: skip
    events = chat.say("something spicy under 500")
    calls = {c["name"]: c["args"] for c in names(events, "tool_call")}
    assert calls["add_to_cart"]["max_total"] == 500  # the model passed none; Genie filled it in
    assert calls["preview_order"]["max_total"] == 500
    assert db.scalar(select(Cart.max_total)) == 500
    assert chat.state["stated_budget"] == 500


def test_the_budget_survives_the_next_turns_but_an_explicit_value_wins(db, agent_env) -> None:
    chat = make_chat(
        db, make_user(db),
        scripted(
            [search_spicy, add_first_found(), preview, say("Place it?")],
            [lambda _: Reply(calls=[("preview_order", {"max_total": 450})]), say("ok")],
        ),
    )  # fmt: skip
    chat.say("spicy under 500")
    events = chat.say("show it again")  # no new budget in this message
    assert names(events, "tool_call")[0]["args"]["max_total"] == 450  # model's own value kept
    assert chat.state["stated_budget"] == 500


def test_the_system_prompt_states_the_budget_and_price_rules() -> None:
    from app.agent.prompts import RULES

    assert "max_total=500" in RULES and "above your usual ₹300" in RULES
    assert "₹343" in RULES


# ------------------------------------------------------------------ debug endpoint
def test_debug_stream_test_is_a_404_unless_enabled(db_client) -> None:
    assert get_settings().debug_endpoints is False
    assert db_client.get("/api/debug/stream-test?seconds=1").status_code == 404


def test_debug_stream_test_streams_pings_when_enabled(db_client, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "debug_endpoints", True)
    r = db_client.get("/api/debug/stream-test?seconds=2")
    assert r.status_code == 200
    assert r.text.count(": ping") == 2 and "event: done" in r.text


def test_vercel_config_sets_the_function_duration() -> None:
    from pathlib import Path

    config = json.loads(Path("vercel.json").read_text())
    assert config["functions"]["app/main.py"]["maxDuration"] == 300
    assert config["regions"] == ["sin1"]  # the earlier setting is still there


def test_turn_deadline_default_is_below_the_platform_limit() -> None:
    assert get_settings().chat_turn_deadline_s < 300
    assert store is not None and FakeChain is not None and app is not None  # imports used

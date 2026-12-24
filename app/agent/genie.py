"""The Genie agent loop: ONE function, `run_turn`, used by the web endpoint and (in L5) by
headless evals.

One turn, in words:
  1. save the user's message; read the profile and cart through MCP (fresh every turn, so
     "make it two" works without trusting the model's memory);
  2. build [system prompt + cart line + recent history] and call the LLM chain;
  3. if the model asks for tools, run them ONE AT A TIME through the MCP client, put the
     compacted results back into the conversation and call the LLM again;
  4. stop at a plain text reply, or after LLM_MAX_TOOL_STEPS calls (then ask for detail).

Every place_order goes through policy.check_place_order BEFORE it is sent. The model can
want what it likes; only a real, plain user "yes" lets an order through.

The function is a generator of Events, so the browser sees text and tool calls the moment
they happen instead of after the whole turn.
"""

import json
import logging
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.agent import compact, policy, prompts, store
from app.agent.events import Event
from app.agent.llm import (
    AllModelsFailed,
    AttemptStart,
    LLMChain,
    LLMRequestError,
    LLMResult,
    Retract,
    TextDelta,
)
from app.agent.mcp_client import McpToolClient, ToolOutcome
from app.core.config import get_settings
from app.models import AuditEvent, ChatSession, User

logger = logging.getLogger(__name__)

BUSY_MESSAGE = "Genie is busy right now; please try again in a minute."
DEADLINE_MESSAGE = (
    "Sorry, this is taking longer than expected, so I stopped. Nothing was ordered. "
    "Please try again, maybe with a simpler request."
)
NEED_DETAIL = (
    "I need a bit more detail to get this right. Could you tell me the dish or cuisine, "
    "and a budget or spice level?"
)
CART_TOOLS = {"view_cart", "add_to_cart", "update_cart_item", "clear_cart"}


def _audit(db: Session, user: User, kind: str, payload: dict[str, Any], now: datetime) -> None:
    """Append-only audit row. Never raises: auditing must not break a chat."""
    try:
        db.add(AuditEvent(user_id=user.id, type=kind, payload=payload, created_at=now))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("could not write %s audit row", kind)


def _call_mcp(mcp: McpToolClient, name: str, args: dict[str, Any]) -> ToolOutcome:
    """A tool call that never raises: transport trouble becomes a normal error outcome."""
    started = time.perf_counter()
    try:
        return mcp.call_tool(name, args)
    except Exception:
        logger.exception("MCP call %s failed", name)
        ms = round((time.perf_counter() - started) * 1000)
        err = {
            "code": "TOOL_UNAVAILABLE",
            "message": "The tool could not be reached.",
            "details": {},
        }
        return ToolOutcome(False, {"error": err}, ms)


def _preview_event(d: dict[str, Any]) -> Event:
    return Event(
        "preview",
        {
            "confirmation_id": d["confirmation_id"],
            "restaurant": d["restaurant_name"],
            "items": d["items"],
            "subtotal": d["subtotal"],
            "fee": d["delivery_fee"],
            "total": d["total"],
            "eta": d["eta_minutes"],
            "address": d["delivery_address"],
            "warnings": d.get("warnings", []),
            "requires_acknowledgement": d.get("requires_acknowledgement", []),
        },
    )


def run_turn(
    db: Session,
    user: User,
    session: ChatSession,
    user_text: str,
    *,
    chain: LLMChain,
    mcp: McpToolClient,
    now: Callable[[], datetime],
) -> Iterator[Event]:
    """Run one user message to a final reply, yielding events as things happen."""
    settings = get_settings()
    started = time.perf_counter()
    yield Event("session", {"session_id": str(session.id)})

    user_row = store.add_message(db, session, "user", {"text": user_text}, now())
    state: dict[str, Any] = dict(session.state or policy.new_state())
    budget = policy.stated_budget(user_text)
    if budget:  # remember it: add_to_cart / preview_order get it as max_total (see _run_tool)
        state["stated_budget"] = budget
        store.save_state(db, session, dict(state))

    # ---- context: tools, profile, cart (all through MCP, like any other client)
    try:
        tools = mcp.list_tools()
    except Exception:
        logger.exception("could not list MCP tools")
        yield Event("error", {"message": "Genie could not reach its tools. Please try again."})
        return
    profile = _call_mcp(mcp, "get_profile", {})
    cart = _call_mcp(mcp, "view_cart", {})
    if cart.ok:
        yield Event("cart", cart.data)
    system = prompts.build_system(
        profile.data if profile.ok else {}, cart.data if cart.ok else {}, state
    )

    history = compact.shrink_old_results(
        compact.trim_history(
            store.recent_chat_messages(db, session, settings.chat_history_max_messages),
            settings.chat_history_max_messages,
        )
    )
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}, *history]

    usage = {"llm_calls": 0, "tool_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    first_call_prompt_tokens: int | None = None
    last_model = ""

    def recorder(payload: dict[str, Any]) -> None:
        _audit(db, user, "llm_call", payload, now())

    def out_of_time() -> bool:
        return time.perf_counter() - started >= settings.chat_turn_deadline_s

    finished = False
    for step in range(settings.llm_max_tool_steps):
        if out_of_time():  # stop BEFORE the platform kills us; a killed stream says nothing
            yield Event("token", {"text": DEADLINE_MESSAGE})
            store.add_message(
                db, session, "assistant", {"text": DEADLINE_MESSAGE}, now(), last_model
            )
            finished = True
            break
        result: LLMResult | None = None
        try:
            for ev in chain.complete(messages, tools, recorder, step):
                if isinstance(ev, AttemptStart):
                    yield Event(
                        "model",
                        {"provider": ev.provider, "model": ev.model, "attempt": ev.attempt},
                    )
                elif isinstance(ev, TextDelta):
                    yield Event("token", {"text": ev.text})
                elif isinstance(ev, Retract):
                    yield Event("retract", {})
                else:
                    result = ev
        except AllModelsFailed as exc:
            attempts = [
                {"model": f"{a.provider}:{a.model}", "error": a.error_class} for a in exc.attempts
            ]
            yield Event("error", {"message": BUSY_MESSAGE, "attempts": attempts})
            return
        except LLMRequestError:
            yield Event("error", {"message": "Something went wrong on our side. Please try again."})
            return
        assert result is not None
        usage["llm_calls"] += 1
        usage["prompt_tokens"] += result.prompt_tokens or 0
        usage["completion_tokens"] += result.completion_tokens or 0
        if first_call_prompt_tokens is None:
            first_call_prompt_tokens = result.prompt_tokens
        last_model = f"{result.provider}:{result.model}"

        calls = [
            {
                "id": c.id,
                "name": c.name,
                "arguments": c.arguments,
                **({"extra_content": c.extra_content} if c.extra_content else {}),
            }
            for c in result.tool_calls
        ]
        store.add_message(
            db, session, "assistant", {"text": result.text, "tool_calls": calls}, now(), last_model
        )
        messages.append(store.to_llm_message(_last_row(db, session)))

        if not result.tool_calls:
            finished = True
            break

        for call in result.tool_calls:
            usage["tool_calls"] += 1
            yield from _run_tool(
                db, user, session, mcp, call.id, call.name, call.arguments, user_text,
                user_row.id, state, now, messages, expired=out_of_time(),
            )  # fmt: skip
    if not finished:
        # The model kept calling tools without ever answering: stop and ask the user.
        yield Event("token", {"text": NEED_DETAIL})
        store.add_message(db, session, "assistant", {"text": NEED_DETAIL}, now(), last_model)

    yield Event(
        "done",
        {
            "usage": {
                **usage,
                "first_call_prompt_tokens": first_call_prompt_tokens,
                "ms": round((time.perf_counter() - started) * 1000),
                "model": last_model,
                "prompt_version": prompts.PROMPT_VERSION,
            }
        },
    )


def _last_row(db: Session, session: ChatSession) -> Any:
    return store.all_messages(db, session)[-1]


def _run_tool(
    db: Session,
    user: User,
    session: ChatSession,
    mcp: McpToolClient,
    call_id: str,
    name: str,
    raw_arguments: str,
    user_text: str,
    user_message_id: int,
    state: dict[str, Any],
    now: Callable[[], datetime],
    messages: list[dict[str, Any]],
    expired: bool = False,
) -> Iterator[Event]:
    """Run one tool call (through the gate if needed), report it, store its result.

    `expired`: the turn is past its deadline, so the call is NOT executed; the model gets a
    plain error result (every tool call must have a result, or the history is invalid).
    """
    try:
        args = json.loads(raw_arguments or "{}")
    except json.JSONDecodeError:
        args = {}
    args = {k: v for k, v in args.items() if v is not None}
    # The user's stated budget caps the cart even if the model forgot to pass max_total.
    if name in ("add_to_cart", "preview_order") and state.get("stated_budget"):
        args.setdefault("max_total", state["stated_budget"])
    yield Event("tool_call", {"id": call_id, "name": name, "args": args})

    started = time.perf_counter()
    if expired:
        err = {"code": "TURN_DEADLINE", "message": "Out of time for this turn.", "details": {}}
        outcome = ToolOutcome(False, {"error": err}, 0)
    elif name == "place_order":
        decision = policy.check_place_order(state, args, user_text, user_message_id)
        if not decision.allowed:
            _audit(
                db, user, "genie_gate_block",
                {"tool": name, "reason": decision.reason, "stage": state.get("stage")}, now(),
            )  # fmt: skip
            yield Event("gate", {"tool": name, "reason": decision.reason})
            outcome = ToolOutcome(False, policy.blocked_result(), 0)
        else:
            outcome = _call_mcp(mcp, name, decision.args)
    else:
        outcome = _call_mcp(mcp, name, args)
    ms = outcome.ms or round((time.perf_counter() - started) * 1000)

    # Update the state machine (a gate-blocked call changes nothing) and persist it.
    if not (name == "place_order" and outcome.error_code == policy.BLOCK_CODE):
        new_state = policy.apply_result(
            state, name, outcome.ok, outcome.data, user_message_id, now().isoformat()
        )
        # The stated budget outlives the confirmation machine; an order ends it.
        if name != "place_order" or not outcome.ok:
            new_state["stated_budget"] = state.get("stated_budget")
        state.clear()
        state.update({k: v for k, v in new_state.items() if v is not None})
        store.save_state(db, session, dict(state))

    yield Event(
        "tool_result",
        {
            "id": call_id,
            "name": name,
            "ok": outcome.ok,
            "error_code": outcome.error_code,
            "summary": compact.summarize_result(name, outcome.ok, outcome.data),
            "ms": ms,
        },
    )
    if outcome.ok and name in CART_TOOLS:
        yield Event("cart", outcome.data)
    elif outcome.ok and name == "preview_order":
        yield _preview_event(outcome.data)
    elif outcome.ok and name in ("place_order", "cancel_order"):
        fresh = _call_mcp(mcp, "view_cart", {})
        if fresh.ok:
            yield Event("cart", fresh.data)

    text = compact.compact_result(name, outcome.ok, outcome.data)
    store.add_message(
        db, session, "tool",
        {
            "tool_call_id": call_id, "name": name, "text": text, "ok": outcome.ok,
            "error_code": outcome.error_code,
            "summary": compact.summarize_result(name, outcome.ok, outcome.data), "ms": ms,
        },
        now(),
    )  # fmt: skip
    messages.append({"role": "tool", "tool_call_id": call_id, "content": text})

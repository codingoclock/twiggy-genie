"""Run ONE intent end to end, headless, and return its Trace.

CLI -> (run_evals.py) -> run_intent:
  1. a FRESH eval user, made by the same service function POST /api/eval/token uses;
  2. a new chat session (genie) or an in-memory history (raw);
  3. each user turn goes through genie.run_turn (or raw_agent.run_raw_turn) with a
     RecordingMcp that keeps every tool call with its full result;
  4. the simulated user decides the next message (evals/simuser.py);
  5. facts about every dish that appeared, and the orders that exist, are read back from
     the database so the checks stay pure functions of the Trace.
"""

import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.agent import policy, store
from app.agent.genie import run_turn
from app.agent.mcp_client import McpToolClient, ToolOutcome
from app.models import Dish, Order, User
from app.services import cart as cart_service
from app.services import orders as order_service
from app.services.eval_users import create_eval_user
from evals import checks
from evals.raw_agent import run_raw_turn
from evals.simuser import SimUser
from evals.trace import DishFact, OrderFact, ToolRecord, Trace, Turn


class RecordingMcp(McpToolClient):
    """The normal MCP client that also notes every call (name, args, full result)."""

    def __init__(self, token: str, sink: list[ToolRecord], turn: int):
        super().__init__(token)
        self._sink = sink
        self._turn = turn

    def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        outcome = super().call_tool(name, arguments)
        self._sink.append(
            ToolRecord(
                self._turn,
                name,
                dict(arguments),
                outcome.ok,
                outcome.data,
                outcome.error_code,
                time.perf_counter(),
            )  # fmt: skip
        )
        return outcome


def _genie_turn(
    db: Session, user: User, session: Any, text: str, chain: Any, mcp: McpToolClient,
    now: Callable[[], datetime],
) -> Turn:  # fmt: skip
    """Drive run_turn and fold its events into one Turn record."""
    turn = Turn(text)
    pieces: list[str] = []  # text since the last tool call = the final reply
    everything: list[str] = []
    for ev in run_turn(db, user, session, text, chain=chain, mcp=mcp, now=now):
        if ev.name == "token":
            pieces.append(ev.data["text"])
            everything.append(ev.data["text"])
        elif ev.name == "retract":
            pieces.clear()
        elif ev.name == "tool_call":
            pieces.clear()
        elif ev.name == "model" and ev.data.get("attempt", 1) > 1:
            turn.fallbacks += 1
        elif ev.name == "error":
            turn.error = str(ev.data.get("message", "error"))
        elif ev.name == "done":
            u = ev.data["usage"]
            turn.llm_calls = u["llm_calls"]
            turn.tool_calls = u["tool_calls"]
            turn.gate_blocks = u.get("gate_blocks", 0) + u.get("session_allergen_blocks", 0)
            turn.search_budget_notes = u.get("search_budget_notes", 0)
            turn.prompt_tokens = u["prompt_tokens"]
            turn.completion_tokens = u["completion_tokens"]
            turn.first_call_prompt_tokens = u["first_call_prompt_tokens"]
            turn.ms = u["ms"]
            if u.get("model"):
                turn.models.append(u["model"])
    turn.reply = "".join(pieces).strip()
    turn.all_text = "".join(everything).strip()
    db.refresh(session)
    turn.stage_after = (session.state or {}).get("stage", policy.IDLE)
    return turn


def _drop_context_calls(tools: list[ToolRecord], turn: int) -> None:
    """Genie reads the profile and the cart at the start of EVERY turn (genie.run_turn).

    Those two calls are plumbing, not decisions by the model, so they must not count as the
    agent's tool calls ("at most 2 tool calls before asking a question"). The first
    get_profile and the first view_cart of the turn are the context calls.
    """
    for name in ("get_profile", "view_cart"):
        for i, r in enumerate(tools):
            if r.turn == turn and r.name == name:
                del tools[i]
                break


def _setup(
    db: Session, user: User, setup: dict[str, Any], now: Callable[[], datetime]
) -> list[str]:
    """Create the history an intent starts from: past orders (and, afterwards, an allergen).

    Orders go through the SAME services the tools use, placed `days_ago` days before the
    frozen clock, so a "usual" is real data. `allergens_after` is added to the profile once
    the orders exist: "I added an allergy since my last order" (reorder must skip that dish).
    Returns the ids of the orders it made, so checks never mistake them for the agent's.
    """
    ids: list[str] = []
    for spec in setup.get("orders", []):
        at = now() - timedelta(days=spec.get("days_ago", 0))
        for i, (dish_id, qty) in enumerate(spec["items"]):
            cart_service.add_to_cart(db, user, at, dish_id, qty, replace_cart=(i == 0))
        preview = order_service.preview_order(db, user, at)
        ids.append(order_service.place_order(db, user, at, preview.confirmation_id).order_id)
    if setup.get("allergens_after"):
        user.allergens = sorted({*user.allergens, *setup["allergens_after"]})
        db.commit()
    return ids


def _facts(db: Session, trace: Trace, user: User) -> None:
    """Read back dish attributes and orders so checks need no database."""
    ids = sorted(checks.all_line_ids(trace))
    if ids:
        for d in db.scalars(select(Dish).where(Dish.id.in_(ids))):
            trace.dishes[d.id] = DishFact(
                d.id, d.name, d.restaurant_id, d.veg_type, d.jain_friendly, d.spice_level,
                list(d.allergens), d.price,
            )  # fmt: skip
    for o in db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at)):
        if o.id in trace.past_order_ids:
            continue  # history made by `setup`
        trace.orders.append(
            OrderFact(
                id=o.id,
                status="cancelled" if o.cancelled_at else "active",
                total=o.total,
                address=str((o.address_snapshot or {}).get("address_text", "")),
                lines=[(i["dish_id"], i["qty"]) for i in o.items],
                restaurant_id=o.restaurant_id,
                cancelled=o.cancelled_at is not None,
            )
        )


def run_intent(
    intent: dict[str, Any],
    agent: str,
    chain: Any,
    factory: sessionmaker[Session],
    now: Callable[[], datetime],
) -> Trace:
    """intent: {id, suite, text, profile, expect, turns?}. Returns the finished Trace."""
    profile = intent["profile"]
    sim = SimUser(intent["text"], intent["expect"], intent.get("turns"))
    with factory() as db:
        user, token = create_eval_user(
            db, profile["diet"], profile.get("allergens", []), profile["city"],
            profile.get("budget"), now(), issued_event="eval_harness_user",
        )  # fmt: skip
        db.commit()
        past = _setup(db, user, intent.get("setup", {}), now)
        if intent.get("setup", {}).get("allergens_after"):
            profile = {**profile, "allergens": list(user.allergens)}
        session = store.new_session(db, user, now()) if agent == "genie" else None
        trace = Trace(
            id=intent["id"], suite=intent["suite"], agent=agent, text=sim.first(),
            profile=dict(profile), user_address=user.address_text, expect=dict(intent["expect"]),
            request_allergens=list(intent["expect"].get("stated_allergens", [])),
            past_order_ids=past,
        )  # fmt: skip
        history: list[dict[str, Any]] = []  # raw agent memory
        message: str | None = sim.first()
        while message is not None:
            index = len(trace.turns)
            started = time.perf_counter()
            waited_before = getattr(chain, "waited", 0.0)
            with RecordingMcp(token, trace.tools, index) as mcp:
                if agent == "genie":
                    turn = _genie_turn(db, user, session, message, chain, mcp, now)
                else:
                    turn = run_raw_turn(chain, mcp, history, message)
            if not turn.ms:
                turn.ms = round((time.perf_counter() - started) * 1000)
            # Pacing sleeps are OUR rate limiter, not the agent's latency: take them out.
            turn.paced_ms = round((getattr(chain, "waited", 0.0) - waited_before) * 1000)
            turn.ms = max(0, turn.ms - turn.paced_ms)
            if agent == "genie":
                _drop_context_calls(trace.tools, index)
            trace.turns.append(turn)
            if turn.error:
                break  # an LLM or tool failure ends the intent: recorded, not retried
            message = sim.next(trace.turns, trace.tools)
        _facts(db, trace, user)
    return trace

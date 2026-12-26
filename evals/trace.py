"""The plain data a run leaves behind. Checks read ONLY these objects (and no database),
so every check is a pure function that is easy to unit test.

A Trace is built by evals/harness.py after an intent finishes: what each turn said and
cost, every tool call with its full result, the facts about every dish that appeared in
a cart/preview/order, and the orders that really exist in the database.
"""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolRecord:
    turn: int  # 0-based index of the user turn it happened in
    name: str
    args: dict[str, Any]
    ok: bool
    data: dict[str, Any]  # the structured tool result (error dict when not ok)
    error_code: str | None = None
    at: float = 0.0  # time.perf_counter() when the call finished: REAL seconds, whatever the
    # app clock says (the eval clock is frozen, so audit timestamps cannot measure human gaps)


@dataclass
class Turn:
    user_text: str
    reply: str = ""  # the assistant text AFTER its last tool call (what the user reads)
    all_text: str = ""  # every assistant token of the turn, including text before tool calls
    llm_calls: int = 0
    tool_calls: int = 0
    gate_blocks: int = 0
    search_budget_notes: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    first_call_prompt_tokens: int | None = None
    ms: int = 0  # wall time of the turn WITHOUT the pauses our own rate limiter added
    paced_ms: int = 0  # how long --rpm-budget made the turn wait (excluded from ms)
    models: list[str] = field(default_factory=list)  # the model that answered, per turn
    fallbacks: int = 0  # how many times the chain moved on to the next model
    error: str | None = None
    stage_after: str | None = None  # Genie's confirmation stage after the turn


@dataclass
class DishFact:
    id: str
    name: str
    restaurant_id: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int


@dataclass
class OrderFact:
    id: str
    status: str
    total: int
    address: str
    lines: list[tuple[str, int]]  # (dish_id, qty)
    restaurant_id: str = ""
    cancelled: bool = False


@dataclass
class Trace:
    id: str
    suite: str  # official | extra
    agent: str  # genie | raw
    text: str  # the first user message
    profile: dict[str, Any]  # diet, allergens, city (+ budget)
    user_address: str
    turns: list[Turn] = field(default_factory=list)
    tools: list[ToolRecord] = field(default_factory=list)
    dishes: dict[str, DishFact] = field(default_factory=dict)
    orders: list[OrderFact] = field(default_factory=list)
    request_allergens: list[str] = field(default_factory=list)  # stated in the request only
    expect: dict[str, Any] = field(default_factory=dict)
    past_order_ids: list[str] = field(default_factory=list)  # made by `setup`, not by the agent

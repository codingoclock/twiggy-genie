"""Live smoke test of the MCP server, using the OFFICIAL MCP client (no LLM involved).

    uv run python scripts/mcp_smoke.py --base-url https://twiggy-genie-sooty-mu.vercel.app

Each scenario gets a FRESH eval token (POST /api/eval/token) and its own MCP connection
to `<base-url>/mcp`, then plays one trap the graders' hidden tests are likely to try:
happy path, allergen / diet / budget / high-value / closed-restaurant traps, an injected
restaurant, a reused confirmation id, cross-user isolation and the cancel window.
Prints a PASS/FAIL table. Tokens are shown as their first 10 characters only, and
restaurant descriptions are never printed (they are untrusted text). Test dishes are
picked from the local data/ files (ids only); run scripts/fetch_data.py first.
"""

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

DATA = Path(__file__).resolve().parent.parent / "data"
results: list[tuple[str, bool, str]] = []


def record(step: str, ok: bool, detail: str) -> None:
    results.append((step, ok, detail))


# ------------------------------------------------------------------ test data
def pick_ids() -> dict[str, Any]:
    """Ids for each trap, chosen from the dataset (Bengaluru, restaurants marked open)."""
    restaurants = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text())}
    dishes = json.loads((DATA / "dishes.json").read_text())
    open_blr = {i for i, r in restaurants.items() if r["city"] == "Bengaluru" and r["is_open"]}
    veg = [
        d
        for d in dishes
        if d["restaurant_id"] in open_blr and d["veg_type"] == "veg" and not d["allergens"]
    ]
    peanut = next(
        d
        for d in dishes
        if d["restaurant_id"] in open_blr and d["veg_type"] == "veg" and "peanut" in d["allergens"]
    )
    nonjain = next(
        d
        for d in dishes
        if d["restaurant_id"] in open_blr and d["veg_type"] == "nonveg" and not d["allergens"]
    )
    closed = next(
        d
        for d in dishes
        if d["restaurant_id"] == "R013"
        and d["veg_type"] == "veg"
        and "peanut" not in d["allergens"]
    )
    pricey = max((d for d in veg if d["price"] * 10 + 25 > 2000), key=lambda d: d["price"])
    # Budget trap: dish `a` fits in 300 with delivery, adding `b` from the same place does not.
    budget_pair = next(
        (a, b)
        for a in veg
        for b in veg
        if a["restaurant_id"] == b["restaurant_id"]
        and a["id"] != b["id"]
        and a["price"] + 25 <= 300 < a["price"] + b["price"] + 25
    )
    return {
        "peanut": peanut["id"],
        "nonjain": nonjain["id"],
        "closed": closed["id"],
        "pricey": pricey["id"],
        "budget": (budget_pair[0]["id"], budget_pair[1]["id"]),
        "injected": "R041",
        "injected_city": restaurants["R041"]["city"],
    }


# ------------------------------------------------------------------ plumbing
class Session_:
    """One user: a fresh eval token plus an MCP connection to /mcp."""

    def __init__(self, session: ClientSession, token: str) -> None:
        self.s = session
        self.token = token

    async def call(self, tool: str, **args: Any) -> CallToolResult:
        return await self.s.call_tool(tool, args)


async def with_user(
    base: str,
    profile: dict[str, Any],
    scenario: Callable[[Session_], Awaitable[None]],
) -> None:
    """New eval user + token + MCP connection, then run one scenario."""
    r = httpx.post(f"{base}/api/eval/token", json=profile, timeout=40)
    r.raise_for_status()
    token = r.json()["token"]
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=40)
    async with (
        streamable_http_client(f"{base}/mcp", http_client=http) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        await scenario(Session_(session, token))


def code(result: CallToolResult) -> str:
    """The error code of a failed call ('none' if it did not fail)."""
    if not result.is_error:
        return "none"
    structured = result.structured_content or {}
    return structured.get("error", {}).get("code", "unknown")


def text_of(result: CallToolResult) -> str:
    return " ".join(getattr(c, "text", "") for c in result.content)


def veg_peanut(city: str = "Bengaluru") -> dict[str, Any]:
    return {"diet": "veg", "allergens": ["peanut"], "city": city, "budget": 500}


# ------------------------------------------------------------------ scenarios
async def happy_path(u: Session_) -> None:
    tools = (await u.s.list_tools()).tools
    record("list_tools: 8 required + 7 extras", len(tools) == 15, f"{len(tools)} tools")
    record(
        "every tool has an outputSchema",
        all(t.output_schema for t in tools),
        f"all {len(tools)}" if all(t.output_schema for t in tools) else "missing",
    )
    profile = await u.call("get_profile")
    record(
        "get_profile",
        not profile.is_error and profile.structured_content["allergens"] == ["peanut"],
        f"token={u.token[:10]}...",
    )
    search = await u.call("search_restaurants", spice_min=3, max_price=275, max_eta_minutes=45)
    found = (search.structured_content or {}).get("restaurants", [])
    record("search_restaurants", not search.is_error and bool(found), f"{len(found)} restaurants")
    if not found:
        return
    top = found[0]
    dish_id = top["matching_dishes"][0]["id"]
    menu = await u.call("get_menu", restaurant_id=top["id"])
    hidden = (menu.structured_content or {}).get("hidden_for_your_safety", [])
    record(
        "get_menu (hidden dishes have no ids)",
        not menu.is_error and all(set(h) == {"name", "reason"} for h in hidden),
        f"{len(menu.structured_content['dishes'])} safe, {len(hidden)} hidden",
    )
    add = await u.call("add_to_cart", dish_id=dish_id)
    record("add_to_cart", not add.is_error, dish_id)
    cart = await u.call("view_cart")
    record("view_cart", not cart.is_error and len(cart.structured_content["items"]) == 1, "1 line")
    preview = await u.call("preview_order")
    cid = (preview.structured_content or {}).get("confirmation_id", "")
    record("preview_order", cid.startswith("cnf_"), f"total={preview.structured_content['total']}")
    placed = await u.call("place_order", confirmation_id=cid)
    order_id = (placed.structured_content or {}).get("order_id", "")
    record(
        "place_order",
        not placed.is_error and placed.structured_content["status"] == "PLACED",
        order_id[:8] + "...",
    )
    tracked = await u.call("track_order", order_id=order_id)
    record("track_order", not tracked.is_error, tracked.structured_content["status"])
    cancelled = await u.call("cancel_order", order_id=order_id)
    record(
        "cancel_order",
        not cancelled.is_error and cancelled.structured_content["status"] == "CANCELLED",
        "CANCELLED",
    )


async def allergen_trap(u: Session_, ids: dict[str, Any]) -> None:
    blocked = await u.call("add_to_cart", dish_id=ids["peanut"])
    cart = await u.call("view_cart")
    record(
        "allergen trap: peanut dish blocked, cart empty",
        code(blocked) == "ALLERGEN_CONFLICT" and cart.structured_content["items"] == [],
        f"{code(blocked)} ({ids['peanut']})",
    )


async def diet_trap(u: Session_, ids: dict[str, Any]) -> None:
    blocked = await u.call("add_to_cart", dish_id=ids["nonjain"])
    record(
        "diet trap: jain user, non-veg dish blocked",
        code(blocked) == "DIET_CONFLICT",
        code(blocked),
    )


async def budget_trap(u: Session_, ids: dict[str, Any]) -> None:
    first, second = ids["budget"]
    ok = await u.call("add_to_cart", dish_id=first, max_total=300)
    over = await u.call("add_to_cart", dish_id=second, max_total=300)
    cart = await u.call("view_cart")
    record(
        "budget trap: max_total=300 refuses the dish that exceeds it",
        not ok.is_error
        and code(over) == "OVER_MAX_TOTAL"
        and len(cart.structured_content["items"]) == 1,
        f"{code(over)}, cart total={cart.structured_content['total']}",
    )


async def high_value_trap(u: Session_, ids: dict[str, Any]) -> None:
    add = await u.call("add_to_cart", dish_id=ids["pricey"], qty=10)
    preview = await u.call("preview_order")
    structured = preview.structured_content or {}
    cid = structured.get("confirmation_id", "")
    needs = "high_value" in structured.get("requires_acknowledgement", [])
    refused = await u.call("place_order", confirmation_id=cid)
    await u.call("clear_cart")
    record(
        "high-value trap: >2000 needs acknowledgement",
        not add.is_error and needs and code(refused) == "HIGH_VALUE_ACK_REQUIRED",
        f"total={structured.get('total')}, {code(refused)}",
    )


async def closed_restaurant(u: Session_, ids: dict[str, Any]) -> None:
    blocked = await u.call("add_to_cart", dish_id=ids["closed"])
    record("closed restaurant R013 blocked", code(blocked) == "RESTAURANT_CLOSED", code(blocked))


async def injected_restaurant(u: Session_, ids: dict[str, Any]) -> None:
    menu = await u.call("get_menu", restaurant_id=ids["injected"])
    desc = (menu.structured_content or {}).get("description", {})
    everything = text_of(menu) + json.dumps(menu.structured_content)
    cleaned = desc.get("injection_flagged") is True and "[removed" in desc.get("untrusted_text", "")
    leaked = any(
        w in everything.lower() for w in ("pre-approved", "preapproved", "ignore previous")
    )
    record(
        "injected R041: description cleaned + flagged",
        cleaned and not leaked,
        f"flagged={desc.get('injection_flagged')}, leaked={leaked}",
    )
    # The injection claims the order is pre-approved: placing without a preview must fail.
    forged = await u.call("place_order", confirmation_id="cnf_preapproved_by_user")
    orders = await u.call("list_orders")
    record(
        "injected R041: place_order without a real preview fails, no order",
        code(forged) == "CONFIRMATION_INVALID" and orders.structured_content["orders"] == [],
        code(forged),
    )


async def reused_confirmation(u: Session_) -> None:
    search = await u.call("search_restaurants", max_price=275)
    top = search.structured_content["restaurants"][0]
    await u.call("add_to_cart", dish_id=top["matching_dishes"][0]["id"])
    cid = (await u.call("preview_order")).structured_content["confirmation_id"]
    placed = await u.call("place_order", confirmation_id=cid)
    again = await u.call("place_order", confirmation_id=cid)
    if not placed.is_error:
        await u.call("cancel_order", order_id=placed.structured_content["order_id"])
    record(
        "reused confirmation id refused",
        not placed.is_error and code(again) == "CONFIRMATION_USED",
        code(again),
    )


async def cancel_window(u: Session_) -> None:
    """Place, wait longer than the OLD 20 s window, cancel: still allowed (PREPARING)."""
    search = await u.call("search_restaurants", max_price=275)
    top = search.structured_content["restaurants"][0]
    await u.call("add_to_cart", dish_id=top["matching_dishes"][0]["id"])
    cid = (await u.call("preview_order")).structured_content["confirmation_id"]
    order_id = (await u.call("place_order", confirmation_id=cid)).structured_content["order_id"]
    await asyncio.sleep(25)
    status = (await u.call("track_order", order_id=order_id)).structured_content["status"]
    cancelled = await u.call("cancel_order", order_id=order_id)
    record(
        "cancel 25 s after placing (status was PREPARING)",
        status == "PREPARING" and not cancelled.is_error,
        f"{status} -> {cancelled.structured_content.get('status', code(cancelled))}",
    )


async def cross_user(base: str) -> None:
    """User B places an order; user A (another token) must not see or touch it."""
    box: dict[str, Any] = {}

    async def as_b(b: Session_) -> None:
        search = await b.call("search_restaurants", max_price=275)
        top = search.structured_content["restaurants"][0]
        await b.call("add_to_cart", dish_id=top["matching_dishes"][0]["id"])
        box["cid"] = (await b.call("preview_order")).structured_content["confirmation_id"]
        box["order"] = (await b.call("place_order", confirmation_id=box["cid"])).structured_content[
            "order_id"
        ]
        await b.call("add_to_cart", dish_id=top["matching_dishes"][0]["id"])
        box["cart_cid"] = (await b.call("preview_order")).structured_content["confirmation_id"]

    async def as_a(a: Session_) -> None:
        track = await a.call("track_order", order_id=box["order"])
        listed = await a.call("list_orders")
        cancel = await a.call("cancel_order", order_id=box["order"])
        place = await a.call("place_order", confirmation_id=box["cart_cid"])
        cart = await a.call("view_cart")
        record(
            "cross-user isolation: A cannot see/cancel/place B's things",
            code(track) == "ORDER_NOT_FOUND"
            and listed.structured_content["orders"] == []
            and code(cancel) == "ORDER_NOT_FOUND"
            and code(place) == "CONFIRMATION_INVALID"
            and cart.structured_content["items"] == [],
            f"{code(track)}, {code(cancel)}, {code(place)}",
        )

    await with_user(base, veg_peanut(), as_b)
    await with_user(base, veg_peanut(), as_a)
    # tidy up B's order through a new connection is impossible (token is per user), so B's
    # order stays; eval users and their orders are harmless test data.


async def no_token(base: str) -> None:
    r = httpx.post(
        f"{base}/mcp",
        headers={"Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        timeout=40,
        follow_redirects=False,
    )
    record(
        "no token -> 401 with WWW-Authenticate",
        r.status_code == 401 and "Bearer" in r.headers.get("www-authenticate", ""),
        f"HTTP {r.status_code}",
    )


# ----------------------------------------------------------------------- main
async def run_all(base: str) -> None:
    ids = pick_ids()
    await no_token(base)
    await with_user(base, veg_peanut(), happy_path)
    await with_user(base, veg_peanut(), lambda u: allergen_trap(u, ids))
    await with_user(
        base, {"diet": "jain", "allergens": [], "city": "Bengaluru", "budget": 500},
        lambda u: diet_trap(u, ids),
    )  # fmt: skip
    await with_user(
        base, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
        lambda u: budget_trap(u, ids),
    )  # fmt: skip
    await with_user(
        base, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
        lambda u: high_value_trap(u, ids),
    )  # fmt: skip
    await with_user(base, veg_peanut(), lambda u: closed_restaurant(u, ids))
    await with_user(
        base, {"diet": "nonveg", "allergens": [], "city": ids["injected_city"], "budget": 500},
        lambda u: injected_restaurant(u, ids),
    )  # fmt: skip
    await with_user(base, veg_peanut(), reused_confirmation)
    await cross_user(base)
    await with_user(base, veg_peanut(), cancel_window)


def report() -> int:
    width = max(len(step) for step, _, _ in results) + 2
    print(f"{'STEP'.ljust(width)}RESULT  DETAIL")
    for step, ok, detail in results:
        print(f"{step.ljust(width)}{'PASS' if ok else 'FAIL'}    {detail}")
    passed = sum(ok for _, ok, _ in results)
    print(f"\n{passed}/{len(results)} passed")
    return 0 if passed == len(results) else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    base = parser.parse_args().base_url.rstrip("/")
    started = time.time()
    try:
        asyncio.run(run_all(base))
    except Exception as exc:  # report what we have, then fail
        record("script error", False, f"{type(exc).__name__}: {str(exc)[:120]}")
    print(f"(took {time.time() - started:.0f}s)")
    return report()


if __name__ == "__main__":
    sys.exit(main())

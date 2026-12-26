"""The frozen contract from the brief, in ONE place, with the names typed out literally.

WHY a separate file: other tests import the names from helpers, so a rename done in both
places would still pass. Here the strings are spelled out, so any rename fails loudly.
"""

import httpx

from app.main import app
from tests.helpers import make_token, make_user
from tests.mcp_helpers import run_as

FROZEN_TOOLS = {
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "cancel_order",
}  # fmt: skip


def test_the_mcp_route_is_exactly_slash_mcp() -> None:
    paths = {getattr(r, "path", None) for r in app.router.routes}
    assert "/mcp" in paths
    assert "/mcp/" not in paths and "/api/mcp" not in paths


def test_mcp_needs_a_bearer_token(mcp_url) -> None:
    r = httpx.post(f"{mcp_url}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, timeout=30)
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Bearer")


def test_the_eight_frozen_tools_exist_with_exact_names(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(session):
        return {t.name: t for t in (await session.list_tools()).tools}

    tools = run_as(mcp_url, token, scenario)
    assert FROZEN_TOOLS <= set(tools)
    assert len(tools) == 15  # the 8 frozen + 7 additive extras


def test_place_order_requires_a_confirmation_id(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(session):
        return {t.name: t for t in (await session.list_tools()).tools}

    place = run_as(mcp_url, token, scenario)["place_order"]
    assert "confirmation_id" in place.input_schema["required"]
    assert "user_id" not in place.input_schema["properties"]


def test_no_tool_accepts_a_user_id(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(session):
        return (await session.list_tools()).tools

    for tool in run_as(mcp_url, token, scenario):
        assert "user_id" not in tool.input_schema.get("properties", {}), tool.name


def test_eval_token_contract(db_client) -> None:
    body = {"diet": "veg", "allergens": ["peanut"], "city": "Pune", "budget": 400}
    r = db_client.post("/api/eval/token", json=body)
    assert r.status_code == 200
    assert list(r.json()) == ["token"]  # exactly {"token": ...} and nothing else
    assert isinstance(r.json()["token"], str) and r.json()["token"]

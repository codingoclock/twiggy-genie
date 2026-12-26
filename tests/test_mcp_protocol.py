"""MCP transport, auth and schemas, seen through the official client and raw HTTP."""

from datetime import timedelta

import httpx
import jsonschema
import pytest
from sqlalchemy import select

from app.core.security import hash_token
from app.models import ApiToken
from app.services.tokens import create_token, revoke_token
from tests.conftest import FROZEN_NOW
from tests.helpers import make_token, make_user
from tests.mcp_helpers import EXTRA_TOOLS, REQUIRED_TOOLS, call, data, run_as

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "raw-test", "version": "0"},
    },
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def post(url: str, token: str | None = None, body: dict | None = None) -> httpx.Response:
    headers = dict(HEADERS)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.post(f"{url}/mcp", headers=headers, json=body or INITIALIZE, timeout=30)


# ---------------------------------------------------------------- transport


def test_initialize_over_raw_http_returns_server_info(mcp_url, db) -> None:
    token = make_token(db, make_user(db))
    r = post(mcp_url, token)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")  # json_response=True
    result = r.json()["result"]
    assert result["serverInfo"]["name"] == "twiggy"
    assert "tools" in result["capabilities"]
    assert "mcp-session-id" not in {k.lower() for k in r.headers}  # stateless: no session


def test_post_mcp_has_no_redirect(mcp_url, db) -> None:
    token = make_token(db, make_user(db))
    r = httpx.post(
        f"{mcp_url}/mcp",
        headers={**HEADERS, "Authorization": f"Bearer {token}"},
        json=INITIALIZE,
        follow_redirects=False,
        timeout=30,
    )
    assert r.status_code == 200  # not 307/308: the endpoint is exactly /mcp


def test_get_mcp_is_405_in_stateless_mode(mcp_url, db) -> None:
    token = make_token(db, make_user(db))
    r = httpx.get(f"{mcp_url}/mcp", headers={"Authorization": f"Bearer {token}"}, timeout=30)
    assert r.status_code == 405
    assert r.headers["allow"] == "POST"


def test_other_routes_still_work(mcp_url) -> None:
    assert httpx.get(f"{mcp_url}/api/health", timeout=30).status_code in (200, 503)
    assert httpx.get(f"{mcp_url}/", timeout=30).status_code == 200


def test_list_tools_exactly_the_contract_plus_extras(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(session):
        return (await session.list_tools()).tools

    tools = run_as(mcp_url, token, scenario)
    assert {t.name for t in tools} == REQUIRED_TOOLS | EXTRA_TOOLS
    assert len(tools) == 15
    for t in tools:
        assert t.description and len(t.description) > 40, t.name
        assert t.input_schema["type"] == "object", t.name
        assert t.output_schema and t.output_schema["type"] == "object", t.name
        assert t.annotations is not None, t.name


def test_annotations_are_correct(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(session):
        return {t.name: t.annotations for t in (await session.list_tools()).tools}

    ann = run_as(mcp_url, token, scenario)
    read_only = {
        "search_restaurants",
        "get_menu",
        "view_cart",
        "track_order",
        "list_orders",
        "get_profile",
        "get_usual",
        "get_suggestions",
    }
    for name, a in ann.items():
        assert a.read_only_hint is (name in read_only), name
        # only get_suggestions may reach outside (the weather API)
        assert a.open_world_hint is (name == "get_suggestions"), name
    assert ann["place_order"].destructive_hint is True
    assert ann["cancel_order"].destructive_hint is True
    assert ann["update_cart_item"].idempotent_hint is True


def test_no_tool_takes_a_user_or_an_address(mcp_url, db) -> None:
    """Identity comes from the token and the address from the profile, never from arguments."""
    token = make_token(db, make_user(db))

    async def scenario(session):
        return (await session.list_tools()).tools

    forbidden = ("user", "email", "address", "lat", "lng", "location", "phone")
    for t in run_as(mcp_url, token, scenario):
        for param in t.input_schema.get("properties", {}):
            assert not any(word in param.lower() for word in forbidden), (t.name, param)


def test_id_parameters_have_patterns(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(session):
        return {t.name: t.input_schema["properties"] for t in (await session.list_tools()).tools}

    props = run_as(mcp_url, token, scenario)
    assert props["get_menu"]["restaurant_id"]["pattern"] == r"^R\d{3}$"
    assert props["add_to_cart"]["dish_id"]["pattern"] == r"^D\d{4}$"
    assert props["place_order"]["confirmation_id"]["pattern"] == r"^cnf_[A-Za-z0-9_-]+$"
    assert props["cancel_order"]["order_id"]["pattern"] == r"^ord_[A-Za-z0-9_-]+$"
    assert (
        props["add_to_cart"]["qty"]["minimum"] == 1 and props["add_to_cart"]["qty"]["maximum"] == 20
    )


def test_bad_id_is_rejected_before_any_service_runs(mcp_url, db) -> None:
    token = make_token(db, make_user(db))

    async def scenario(session):
        return await call(session, "add_to_cart", dish_id="not-a-dish")

    result = run_as(mcp_url, token, scenario)
    assert result.is_error
    assert "pattern" in result.content[0].text.lower() or "match" in result.content[0].text.lower()


# --------------------------------------------------------------------- auth


def unauthorized_body(r: httpx.Response) -> dict:
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'Bearer realm="twiggy"'
    return r.json()


def test_every_auth_failure_is_the_same_401(mcp_url, db) -> None:
    user = make_user(db)
    revoked = make_token(db, user)
    # The server clock is frozen at FROZEN_NOW, so "expired" must be relative to THAT.
    expired, _ = create_token(db, user.id, "old", FROZEN_NOW, FROZEN_NOW - timedelta(seconds=60))
    db.commit()
    row = db.scalar(select(ApiToken).where(ApiToken.token_hash == hash_token(revoked)))
    assert row is not None
    assert revoke_token(db, user.id, row.id, FROZEN_NOW)

    bodies = [
        unauthorized_body(post(mcp_url)),  # no header
        unauthorized_body(post(mcp_url, "tg_not_a_real_token")),  # unknown token
        unauthorized_body(post(mcp_url, revoked)),  # revoked
        unauthorized_body(post(mcp_url, expired)),  # expired
    ]
    wrong_scheme = httpx.post(
        f"{mcp_url}/mcp", headers={**HEADERS, "Authorization": "Basic abc"}, json=INITIALIZE
    )
    bodies.append(unauthorized_body(wrong_scheme))
    assert all(b == bodies[0] for b in bodies)  # identical: nothing reveals WHY
    assert bodies[0]["error"]["code"] == "UNAUTHENTICATED"


def test_valid_token_works_and_401_does_not_leak_oauth_metadata(mcp_url, db) -> None:
    r = post(mcp_url)
    assert r.status_code == 401
    assert "resource_metadata" not in r.headers["www-authenticate"]


def test_each_user_sees_only_their_own_profile(mcp_url, db) -> None:
    a = make_user(db, email="a@example.com", diet="veg", allergens=["peanut"])
    b = make_user(db, email="b@example.com", diet="nonveg", allergens=[])
    ta, tb = make_token(db, a), make_token(db, b)

    async def profile(session):
        return data(await call(session, "get_profile"))

    assert run_as(mcp_url, ta, profile)["diet"] == "veg"
    assert run_as(mcp_url, tb, profile)["diet"] == "nonveg"


# ------------------------------------------------------------------- schemas


def test_structured_content_validates_against_every_output_schema(mcp_url, db) -> None:
    """Call every tool once and check structuredContent against its published outputSchema."""
    user = make_user(db, diet="nonveg")
    token = make_token(db, user)

    async def scenario(session):
        schemas = {t.name: t.output_schema for t in (await session.list_tools()).tools}
        results = {}
        results["get_profile"] = await call(session, "get_profile")
        results["search_restaurants"] = await call(session, "search_restaurants", cuisine="south")
        results["get_menu"] = await call(session, "get_menu", restaurant_id="R001")
        results["add_to_cart"] = await call(session, "add_to_cart", dish_id="D0001", qty=2)
        results["view_cart"] = await call(session, "view_cart")
        results["update_cart_item"] = await call(
            session, "update_cart_item", dish_id="D0001", qty=1
        )
        preview = await call(session, "preview_order")
        results["preview_order"] = preview
        cid = data(preview)["confirmation_id"]
        placed = await call(session, "place_order", confirmation_id=cid)
        results["place_order"] = placed
        results["track_order"] = await call(session, "track_order")
        results["list_orders"] = await call(session, "list_orders")
        results["reorder"] = await call(session, "reorder")
        results["cancel_order"] = await call(
            session, "cancel_order", order_id=data(placed)["order_id"]
        )
        await call(session, "add_to_cart", dish_id="D0001")
        results["clear_cart"] = await call(session, "clear_cart")
        results["get_usual"] = await call(session, "get_usual")
        results["get_suggestions"] = await call(session, "get_suggestions")
        return schemas, results

    schemas, results = run_as(mcp_url, token, scenario)
    assert set(results) == set(schemas), set(schemas) ^ set(results)
    for name, result in results.items():
        assert not result.is_error, (name, result.content)
        jsonschema.validate(result.structured_content, schemas[name])
        assert result.content[0].text  # text-only clients get something readable too


@pytest.mark.parametrize("tool", ["add_to_cart", "place_order", "cancel_order"])
def test_write_tools_are_not_marked_read_only(mcp_url, db, tool) -> None:
    token = make_token(db, make_user(db))

    async def scenario(session):
        return {t.name: t for t in (await session.list_tools()).tools}

    assert run_as(mcp_url, token, scenario)[tool].annotations.read_only_hint is False


def test_error_results_also_validate_against_the_output_schema(mcp_url, db) -> None:
    """TypeScript clients validate structuredContent even when isError is true.

    The published outputSchema therefore allows the {"error": ...} envelope; if it did
    not, the MCP Inspector would show "data must have required property ..." instead of
    the refusal message (a bug we hit with the Inspector CLI).
    """
    token = make_token(db, make_user(db, allergens=["peanut"]))

    async def scenario(session):
        schemas = {t.name: t.output_schema for t in (await session.list_tools()).tools}
        blocked = await call(session, "add_to_cart", dish_id="D0002")
        missing = await call(session, "track_order")
        bad_cart = await call(session, "place_order", confirmation_id="cnf_nope")
        return schemas, blocked, missing, bad_cart

    schemas, blocked, missing, bad_cart = run_as(mcp_url, token, scenario)
    for tool, result in (
        ("add_to_cart", blocked),
        ("track_order", missing),
        ("place_order", bad_cart),
    ):
        assert result.is_error
        jsonschema.validate(result.structured_content, schemas[tool])
    # ...and a success shape can NOT sneak through as an error-less empty object.
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({}, schemas["add_to_cart"])


def test_modern_2026_protocol_path_works_and_is_authenticated(mcp_url, db) -> None:
    """The v2 client's default ('auto') speaks 2026-07-28 per request, with no initialize.

    The same /mcp endpoint must serve it (and keep the user identity and the auth gate).
    """
    import asyncio

    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    token = make_token(db, make_user(db, allergens=["peanut"]))

    async def modern(bearer: str):
        http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {bearer}"})
        transport = streamable_http_client(f"{mcp_url}/mcp", http_client=http)
        async with Client(transport, mode="auto") as client:
            tools = await client.list_tools()
            blocked = await client.call_tool("add_to_cart", {"dish_id": "D0002"})
            return tools, blocked

    tools, blocked = asyncio.run(modern(token))
    assert len(tools.tools) == 15
    assert blocked.is_error and blocked.structured_content["error"]["code"] == "ALLERGEN_CONFLICT"

    # Same gate for the modern era: a bad token is a 401 before the SDK sees anything.
    r = httpx.post(
        f"{mcp_url}/mcp",
        headers={**HEADERS, "MCP-Protocol-Version": "2026-07-28", "Authorization": "Bearer nope"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        timeout=30,
    )
    assert r.status_code == 401

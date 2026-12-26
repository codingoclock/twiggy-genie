"""Helpers for the MCP tests: the official v2 client over real HTTP, with a bearer header."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

REQUIRED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}
EXTRA_TOOLS = {
    "update_cart_item", "clear_cart", "get_profile", "list_orders", "get_usual", "reorder",
    "get_suggestions",
}  # fmt: skip


@contextlib.asynccontextmanager
async def open_session(base_url: str, token: str | None) -> AsyncIterator[ClientSession]:
    """Connect like a real client: Streamable HTTP, bearer header, `initialize` handshake."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    http = httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(30))
    async with (
        streamable_http_client(f"{base_url}/mcp", http_client=http) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield session


def run_as(base_url: str, token: str, scenario: Callable[[ClientSession], Awaitable[Any]]) -> Any:
    """Run one async scenario as the user owning `token` and return its result."""

    async def main() -> Any:
        async with open_session(base_url, token) as session:
            return await scenario(session)

    return asyncio.run(main())


async def call(session: ClientSession, tool: str, **args: Any) -> CallToolResult:
    return await session.call_tool(tool, args)


def data(result: CallToolResult) -> dict[str, Any]:
    """The structured content of a successful call."""
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


def error_code(result: CallToolResult) -> str:
    """The code inside the structured error of a failed call."""
    assert result.is_error
    assert result.structured_content is not None
    return result.structured_content["error"]["code"]

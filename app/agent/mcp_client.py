"""Genie's hands: it calls the SAME MCP tools as any external client (Claude Desktop, a
grader's script), through the official MCP v2 client.

TRANSPORT = IN-PROCESS ASGI. The client talks to our own MCP ASGI app through an httpx
ASGITransport: same protocol (initialize, tools/list, tools/call), same bearer-token
middleware, same tools, but no network hop and no second Vercel invocation (an HTTP call
to ourselves would pay a cold start and a TLS handshake for nothing). Pass `base_url` to
use real HTTP instead (PUBLIC_BASE_URL + "/mcp"), e.g. when running evals against a live
deployment from outside.

WHY A FRESH SESSION PER CALL: our server is stateless (every POST is self-contained), so
a "session" holds nothing worth keeping. One tiny `asyncio.run` per operation keeps this
module synchronous, which is what the agent loop and the SSE generator are, and avoids a
background event-loop thread. The in-process handshake costs a few milliseconds.

TOKEN: Genie authenticates as the signed-in user with a short-lived token minted per chat
request and revoked at its end (see app/web/chat.py). It never reaches the browser.
"""

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.types import ASGIApp

IN_PROCESS_URL = "http://twiggy.internal/mcp"


@dataclass
class ToolOutcome:
    """What a tool call gave back: ok flag, the structured data, and how long it took."""

    ok: bool
    data: dict[str, Any]
    ms: int

    @property
    def error_code(self) -> str | None:
        if self.ok:
            return None
        return str(self.data.get("error", {}).get("code", "UNKNOWN"))


def _slim(schema: Any) -> Any:
    """Shrink a JSON schema for the LLM: it pays for every token, on every call.

    Drops `title` and `default`, and turns `anyOf [X, null]` (how pydantic writes an
    optional parameter) into plain X. Descriptions stay: they carry the safety rules.
    """
    if isinstance(schema, list):
        return [_slim(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    options = schema.get("anyOf")
    if options:
        real = [o for o in options if o.get("type") != "null"]
        if len(real) == 1:
            merged = {k: v for k, v in schema.items() if k != "anyOf"}
            merged.update(real[0])
            return _slim(merged)
    return {k: _slim(v) for k, v in schema.items() if k not in ("title", "default")}


class McpToolClient:
    """Synchronous facade over the async MCP client."""

    def __init__(self, token: str, app: ASGIApp | None = None, base_url: str | None = None):
        self._headers = {"Authorization": f"Bearer {token}"}
        self._base_url = base_url.rstrip("/") + "/mcp" if base_url else IN_PROCESS_URL
        if base_url is None and app is None:
            from app.mcp.server import mcp_asgi_app  # late: keeps this module import-light

            app = mcp_asgi_app
        self._app = None if base_url else app

    def _http_client(self) -> httpx2.AsyncClient:
        transport = httpx2.ASGITransport(app=self._app) if self._app else None
        return httpx2.AsyncClient(
            transport=transport, headers=self._headers, timeout=httpx2.Timeout(30)
        )

    async def _run(self, action: Any) -> Any:
        async with (
            streamable_http_client(self._base_url, http_client=self._http_client()) as (r, w),
            ClientSession(r, w) as session,
        ):
            await session.initialize()
            return await action(session)

    def list_tools(self) -> list[dict[str, Any]]:
        """tools/list converted to OpenAI's `tools` format (once per chat request)."""

        async def action(session: ClientSession) -> list[dict[str, Any]]:
            listed = await session.list_tools()
            return [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description or "",
                        "parameters": _slim(t.input_schema),
                    },
                }
                for t in listed.tools
            ]

        return asyncio.run(self._run(action))  # type: ignore[no-any-return]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        """tools/call. A tool refusal (isError) is a normal outcome, not an exception."""
        started = time.perf_counter()

        async def action(session: ClientSession) -> ToolOutcome:
            result = await session.call_tool(name, arguments)
            data = result.structured_content
            if data is None:  # a protocol-level failure (e.g. bad arguments) has only text
                text = " ".join(getattr(c, "text", "") for c in result.content)
                data = {"error": {"code": "BAD_TOOL_CALL", "message": text[:300], "details": {}}}
            ms = round((time.perf_counter() - started) * 1000)
            return ToolOutcome(ok=not result.is_error, data=data, ms=ms)

        return asyncio.run(self._run(action))  # type: ignore[no-any-return]

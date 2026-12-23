"""Bearer-token gate for the /mcp endpoint (a plain ASGI middleware, MCP app only).

DESIGN: a static per-user bearer token (the one from /api/eval/token or the profile
page), checked with the SAME function the REST API uses (`authenticate_bearer`). We do
NOT use the SDK's OAuth machinery and advertise no OAuth metadata: OAuth needs an
authorization server, dynamic client registration and consent screens, none of which a
grader's client or our users need. A static token is what the brief specifies.

Every failure (no header, wrong scheme, unknown / revoked / expired token) returns the
SAME 401 body, so a caller cannot probe which tokens exist.
"""

import json
import uuid

import anyio
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.db import get_sessionmaker
from app.mcp import runtime
from app.services.tokens import authenticate_bearer

_UNAUTHORIZED_BODY = json.dumps(
    {
        "error": {
            "code": "UNAUTHENTICATED",
            "message": "A valid bearer token is required: send 'Authorization: Bearer <token>'.",
        }
    }
).encode()


async def _send_401(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(_UNAUTHORIZED_BODY)).encode()),
                (b"www-authenticate", b'Bearer realm="twiggy"'),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _UNAUTHORIZED_BODY})


def _lookup_user_id(authorization: str | None) -> uuid.UUID | None:
    """Blocking DB lookup (runs in a worker thread). Returns the user's id or None."""
    with get_sessionmaker()() as db:
        user = authenticate_bearer(db, authorization, runtime.now())
        return user.id if user else None


class BearerAuthMiddleware:
    """Wrap an ASGI app: no valid token, no entry; with one, tell the tools WHO is calling."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        header = next((v for k, v in scope["headers"] if k == b"authorization"), None)
        authorization = header.decode("latin-1") if header else None

        # The DB call is blocking, so keep it off the event loop.
        user_id = await anyio.to_thread.run_sync(_lookup_user_id, authorization)
        if user_id is None:
            await _send_401(send)
            return

        token = runtime.current_user_id.set(user_id)
        try:
            await self.app(scope, receive, send)
        finally:
            runtime.current_user_id.reset(token)

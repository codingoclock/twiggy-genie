"""Plumbing every MCP tool shares: who is calling, time, a DB session, results, audit.

Tools stay tiny: each one just says WHICH service function to call. All the boring
parts (open a session, load the user, turn a DomainError into an isError result, write
the audit row) live here once, so they cannot drift between tools.
"""

import json
import logging
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core import clock
from app.core.db import get_sessionmaker
from app.models import AuditEvent, User
from app.services.errors import DomainError

logger = logging.getLogger(__name__)

# WHO is calling. The auth middleware sets it from the bearer token; tools read it and
# NOTHING ELSE. No tool has a user_id parameter, so a client (or an injected prompt)
# cannot ask for someone else's cart. A ContextVar is per-request, so two users hitting
# the server at the same time never see each other's value.
current_user_id: ContextVar[uuid.UUID | None] = ContextVar("current_user_id", default=None)


def now() -> datetime:
    """The clock for tools and auth: the app-wide clock (app/core/clock.py).

    Kept as a module-level function so tests can still patch it.
    """
    return clock.now()


def _text(summary: str, data: dict[str, Any] | None) -> str:
    """Text for clients that only read `content`: one summary line, then the data as JSON.

    WHY include the JSON: many MCP clients show the model only the text blocks, and
    the model needs the ids (D0123, cnf_...) to take the next step. The MCP spec also
    recommends mirroring structured content as serialized JSON text.
    """
    if data is None:
        return summary
    return summary + "\n" + json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def ok_result(out: BaseModel, summary: str) -> CallToolResult:
    data = out.model_dump(mode="json")
    return CallToolResult(
        content=[TextContent(type="text", text=_text(summary, data))],
        structured_content=data,
    )


def error_result(code: str, message: str, details: dict[str, Any] | None = None) -> CallToolResult:
    """A tool failure the MODEL can act on: isError=true, readable text, structured error.

    WHY a result and not a protocol error: the MCP spec says execution errors belong in
    the tool result so the model can read them and self-correct ("Allergen conflict:
    suggest another dish"). A JSON-RPC error would hide the message from the model.
    """
    payload = {"error": {"code": code, "message": message, "details": details or {}}}
    return CallToolResult(
        content=[TextContent(type="text", text=f"{code}: {message}")],
        structured_content=payload,
        is_error=True,
    )


def run_tool(
    tool: str,
    action: Callable[[Session, User, datetime], BaseModel],
    summarize: Callable[[Any], str],
    **ids: str | None,
) -> CallToolResult:
    """Run ONE service call for the calling user, as its own short transaction.

    - opens a fresh Session (NullPool: connection per call, closed after),
    - loads the user from the context var,
    - maps DomainError -> isError result (message says what to do next),
    - maps anything unexpected -> a generic error (no traceback, no SQL) and logs it,
    - writes an `mcp_tool_call` audit row (tool, ok, error_code, duration, ids only).
    """
    started = time.perf_counter()
    user_id = current_user_id.get()
    error_code: str | None = None
    try:
        if user_id is None:
            raise DomainError("UNAUTHENTICATED", "No signed-in user for this call.")
        with get_sessionmaker()() as db:
            try:
                user = db.get(User, user_id)
                if user is None:
                    raise DomainError("UNAUTHENTICATED", "No signed-in user for this call.")
                out = action(db, user, now())
            except Exception:
                db.rollback()
                raise
        result = ok_result(out, summarize(out))
    except DomainError as exc:
        error_code = exc.code
        result = error_result(exc.code, exc.message, exc.details)
    except Exception:
        logger.exception("MCP tool %s crashed", tool)
        error_code = "INTERNAL_ERROR"
        result = error_result(
            "INTERNAL_ERROR",
            "Something went wrong on our side and the request was not completed. "
            "Nothing was charged. Tell the user, and try again once.",
        )
    audit_tool_call(user_id, tool, error_code, started, ids)
    return result


def audit_tool_call(
    user_id: uuid.UUID | None,
    tool: str,
    error_code: str | None,
    started: float,
    ids: dict[str, str | None],
) -> None:
    """Record one tool call. Never raises: auditing must not break the tool.

    Payload is {tool, ok, error_code, duration_ms} plus the ids the call touched
    (restaurant_id / dish_id / order_id). Never tokens, never free text.
    """
    payload: dict[str, Any] = {
        "tool": tool,
        "ok": error_code is None,
        "error_code": error_code,
        "duration_ms": round((time.perf_counter() - started) * 1000),
    }
    payload.update({k: v for k, v in ids.items() if v})
    try:
        with get_sessionmaker()() as db:
            db.add(
                AuditEvent(user_id=user_id, type="mcp_tool_call", payload=payload, created_at=now())
            )
            db.commit()
    except Exception:
        logger.exception("could not write mcp_tool_call audit row")

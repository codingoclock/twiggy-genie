"""The chat page and its streaming endpoint.

POST /api/chat answers with Server-Sent Events (SSE): a plain HTTP response that stays open
while the agent works and writes one `event:`/`data:` message per thing that happens (a token
of text, a tool call, a cart update). The browser reads them as they arrive, so the user
watches Genie think instead of staring at a spinner.

WHO IS CALLING: the session cookie, plus the same Origin check as every state-changing
route. The browser never sees an API token: for each chat request the server mints a
short-lived token for THIS user, hands it to the in-process MCP client, and revokes it when
the request ends (see below).
"""

import json
import logging
import uuid
from collections.abc import Iterator
from datetime import timedelta
from functools import lru_cache
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent import store
from app.agent.events import Event
from app.agent.genie import run_turn
from app.agent.llm import LLMChain, build_chain
from app.agent.mcp_client import McpToolClient
from app.api.deps import session_user_or_none
from app.core.config import get_settings
from app.core.csrf import check_origin
from app.core.db import get_db
from app.mcp import runtime
from app.models import AuditEvent, User
from app.services import cart as cart_service
from app.services.profile import profile_out
from app.services.tokens import create_token, revoke_token
from app.web.templating import templates

logger = logging.getLogger(__name__)
router = APIRouter()
Db = Annotated[Session, Depends(get_db)]

GENIE_TOKEN_HOURS = 2  # a safety net: the token is revoked at the end of the request anyway
RATE_WINDOW = timedelta(minutes=10)
MAX_MESSAGE_CHARS = 2000
CSP = "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'"


@lru_cache
def _default_chain() -> LLMChain:
    return build_chain()


def get_llm_chain() -> LLMChain:
    """A dependency so tests can swap in a scripted fake LLM."""
    return _default_chain()


class ChatBody(BaseModel):
    session_id: uuid.UUID | None = None
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


def sse(event: Event) -> str:
    """One Server-Sent Event: a name line, a JSON data line, a blank line."""
    return f"event: {event.name}\ndata: {json.dumps(event.data, ensure_ascii=False)}\n\n"


@router.get("/chat", response_class=HTMLResponse)
def chat_page(request: Request, db: Db) -> Response:
    user = session_user_or_none(request, db)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    now = runtime.now()
    session = store.latest_session(db, user, now)
    boot = {
        "session_id": str(session.id),
        "messages": store.messages_for_ui(db, session),
        "cart": cart_service.get_cart(db, user, now).model_dump(mode="json"),
        "profile": profile_out(user).model_dump(mode="json"),
    }
    response = templates.TemplateResponse(request, "chat.html", {"boot": boot})
    # Defence in depth against XSS: only our own scripts and styles may run on this page.
    response.headers["Content-Security-Policy"] = CSP
    return response


@router.post("/chat/new", dependencies=[Depends(check_origin)])
def new_chat(request: Request, db: Db) -> Response:
    user = session_user_or_none(request, db)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    store.new_session(db, user, runtime.now())
    return RedirectResponse("/chat", status_code=303)


def _event_stream(
    db: Session,
    user: User,
    session: Any,
    text: str,
    chain: LLMChain,
    token_plain: str,
    token_id: uuid.UUID,
) -> Iterator[str]:
    """Run the turn and yield SSE text. The token is revoked however this ends."""
    try:
        mcp = McpToolClient(token_plain)
        for event in run_turn(db, user, session, text, chain=chain, mcp=mcp, now=runtime.now):
            yield sse(event)
    except Exception:
        logger.exception("chat turn crashed")
        yield sse(Event("error", {"message": "Something went wrong. Please try again."}))
    finally:
        try:
            revoke_token(db, user.id, token_id, runtime.now())
        except Exception:
            logger.exception("could not revoke the genie token")


@router.post("/api/chat", dependencies=[Depends(check_origin)])
def chat(
    body: ChatBody,
    request: Request,
    db: Db,
    chain: Annotated[LLMChain, Depends(get_llm_chain)],
) -> Response:
    user = session_user_or_none(request, db)
    if user is None:
        return JSONResponse({"error": {"code": "UNAUTHENTICATED", "message": "Log in first."}}, 401)
    now = runtime.now()

    limit = get_settings().chat_rate_limit_per_10min
    if store.recent_message_count(db, user, now - RATE_WINDOW) >= limit:
        return JSONResponse(
            {
                "error": {
                    "code": "RATE_LIMITED",
                    "message": "Too many messages; wait a few minutes.",
                }
            },
            status_code=429,
            headers={"Retry-After": "60"},
        )
    # Someone else's session id behaves exactly like an unknown one (no "forbidden").
    if body.session_id is not None:
        session = store.get_session(db, user, body.session_id)
        if session is None:
            return JSONResponse(
                {"error": {"code": "NOT_FOUND", "message": "No such chat."}}, status_code=404
            )
    else:
        session = store.latest_session(db, user, now)

    db.add(AuditEvent(user_id=user.id, type="chat_message", payload={}, created_at=now))
    # TOKEN STRATEGY: one fresh token per chat request, revoked when the response ends. The
    # plain value lives only in this server process's memory for the length of the request.
    # Storing a per-session token instead would mean keeping a usable secret in the database.
    plain, row = create_token(
        db, user.id, "genie-session", now, now + timedelta(hours=GENIE_TOKEN_HOURS)
    )
    db.commit()

    return StreamingResponse(
        _event_stream(db, user, session, body.message, chain, plain, row.id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",  # tell proxies (nginx) not to hold the stream back
        },
    )

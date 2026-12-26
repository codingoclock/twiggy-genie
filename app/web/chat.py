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
import queue
import threading
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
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
from app.schemas.commerce import OrderOut
from app.services import cart as cart_service
from app.services import orders as order_service
from app.services import preferences as preference_service
from app.services.profile import profile_out
from app.services.simulator import CANCELLED, DELIVERED
from app.services.tokens import create_token, revoke_token
from app.web.templating import templates

logger = logging.getLogger(__name__)
router = APIRouter()
FINAL_STATUSES = {DELIVERED, CANCELLED}
Db = Annotated[Session, Depends(get_db)]

GENIE_TOKEN_HOURS = 2  # a safety net: the token is revoked at the end of the request anyway
RATE_WINDOW = timedelta(minutes=10)
MAX_MESSAGE_CHARS = 2000
HEARTBEAT_S = 10.0  # seconds between `: ping` comments while the agent is busy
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
        **_order_boot(db, user, now),
    }
    response = templates.TemplateResponse(request, "chat.html", {"boot": boot})
    # Defence in depth against XSS: only our own scripts and styles may run on this page.
    response.headers["Content-Security-Policy"] = CSP
    return response


def _order_boot(db: Session, user: User, now: datetime) -> dict[str, Any]:
    """What the page needs to show orders: the usual (for the greeting chip), the last three
    orders (for the Reorder list) and the order still in progress (for the tracking card)."""
    usual = preference_service.get_usual(db, user, now)
    recent = order_service.list_orders(db, user, now, limit=3)
    active = next((o for o in recent if o.status not in FINAL_STATUSES), None)
    return {
        "usual": (
            {"restaurant": usual.usual_restaurant_name, "restaurant_id": usual.usual_restaurant_id}
            if usual is not None and usual.has_usual
            else None
        ),
        "recent_orders": [_recent_row(o) for o in recent],
        "active_order": _recent_row(active) if active else None,
    }


def _recent_row(o: OrderOut) -> dict[str, Any]:
    return {
        "order_id": o.order_id,
        "restaurant": o.restaurant_name,
        "items": [{"name": i.name, "qty": i.qty} for i in o.items],
        "total": o.total,
        "status": o.status,
        "eta_minutes_remaining": o.eta_minutes_remaining,
    }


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
    ref: str,
) -> Iterator[str]:
    """Run the turn and yield SSE text. It ALWAYS ends with a `done` event.

    The agent runs in a worker thread and hands events over a queue. WHY: while the model
    thinks (up to 20 s for one call) nothing is produced, and a silent connection looks dead
    to proxies and users. The waiting loop here sends an SSE comment (`: ping`) every
    HEARTBEAT_S seconds, which clients ignore but intermediaries count as traffic.

    Any exception becomes `error` {message, ref} + `done`, logged with the same 8-character
    `ref` so a user report can be found in the logs. The per-request MCP token is revoked
    however this ends (finished, crashed, or the browser went away).
    """
    events: queue.Queue[Event | None] = queue.Queue()
    cancel = threading.Event()  # set when the browser leaves: stop the agent between events

    def produce() -> None:
        try:
            with McpToolClient(token_plain) as mcp:  # one MCP session for the whole turn
                for event in run_turn(
                    db, user, session, text, chain=chain, mcp=mcp, now=runtime.now
                ):
                    if cancel.is_set():
                        break
                    events.put(event)
        except Exception:
            logger.exception("chat turn crashed (ref %s)", ref)
            message = f"Something went wrong (ref: {ref}). Please try again."
            events.put(Event("error", {"message": message, "ref": ref}))
        finally:
            events.put(None)  # the end marker

    threading.Thread(target=produce, name="genie-turn", daemon=True).start()
    saw_done = False
    try:
        while True:
            try:
                event = events.get(timeout=HEARTBEAT_S)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            if event is None:
                break
            if event.name == "session":
                event.data["ref"] = ref  # lets the browser show a reference even if we die
            saw_done = saw_done or event.name == "done"
            yield sse(event)
        if not saw_done:  # an early return inside run_turn (e.g. all models failed)
            yield sse(Event("done", {"usage": {}}))
    finally:
        cancel.set()
        _revoke_in_new_session(db, user.id, token_id)


def _revoke_in_new_session(db: Session, user_id: uuid.UUID, token_id: uuid.UUID) -> None:
    """Revoke the Genie token on its OWN session: the agent thread may still be using `db`
    (a Session is not safe to share between threads) when the browser disconnects."""
    try:
        with Session(bind=db.get_bind()) as fresh:
            revoke_token(fresh, user_id, token_id, runtime.now())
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
    ref = uuid.uuid4().hex[:8]  # request id: shown to the user on errors, written to the logs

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
        _event_stream(db, user, session, body.message, chain, plain, row.id, ref),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",  # tell proxies (nginx) not to hold the stream back
        },
    )

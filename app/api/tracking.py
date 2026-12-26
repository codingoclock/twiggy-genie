"""G3: live order tracking pushed to the chat page over SSE.

WHY POLLING INSIDE SSE (and not pub/sub or a WebSocket) on serverless:
  - An order's status is not stored and "advanced" by a job: it is a PURE FUNCTION of time
    (app/services/simulator.py). There is no event to publish; the only way to know it
    changed is to compute it again a moment later.
  - Serverless functions share no memory, so an in-process pub/sub would not reach a stream
    that landed on another instance, and a WebSocket needs a long-lived connection broker
    that Vercel functions do not provide. SSE is plain HTTP and we already stream chat with it.
  - So each open stream recomputes the status every TRACKING_POLL_S (2 s) and writes an event
    ONLY when something changed. DB cost: one primary-key lookup of the order plus one of the
    restaurant name per poll per open stream, i.e. about 1 query per second per viewer.
  - A function may not live forever, so a stream ends after TRACKING_STREAM_MAX_S (240 s) with
    a `reconnect` event; the browser's EventSource reconnects by itself and sends
    `Last-Event-ID`, so the new stream continues WITHOUT repeating what the viewer saw.

EVENTS (every `status` carries `id:` = "<STATUS>:<eta minutes>"):
  status    {status, eta_minutes_remaining, timeline, at}     only on change
  done      {status}                                           DELIVERED or CANCELLED: stop
  reconnect {}                                                 lifetime reached: reconnect
  ": ping"  a comment every TRACKING_PING_S so proxies keep the connection

THE LOOP IS A PLAIN GENERATOR taking `read`, `sleep` and `clock` as parameters, so tests
step a frozen clock stage by stage without waiting.
"""

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, utc_now
from app.core import clock
from app.core.config import get_settings
from app.core.db import get_db, get_sessionmaker
from app.models import User
from app.schemas.commerce import OrderOut
from app.services import orders as order_service
from app.services.simulator import CANCELLED, DELIVERED

router = APIRouter(tags=["tracking"])

FINAL = {DELIVERED, CANCELLED}


def event_key(order: OrderOut) -> str:
    """What the viewer sees: the stage and the ETA countdown. Same key = nothing to send."""
    return f"{order.status}:{order.eta_minutes_remaining}"


def format_event(name: str, data: dict, event_id: str | None = None) -> str:
    head = f"id: {event_id}\n" if event_id else ""
    return f"{head}event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def status_event(order: OrderOut, at: datetime) -> str:
    data = {
        "status": order.status,
        "eta_minutes_remaining": order.eta_minutes_remaining,
        "timeline": [t.model_dump() for t in order.timeline],
        "at": at.isoformat(),
    }
    return format_event("status", data, event_key(order))


async def track_stream(
    read: Callable[[], OrderOut],
    *,
    last_event_id: str | None,
    poll_s: float,
    max_s: float,
    ping_s: float,
    now: Callable[[], datetime] = clock.now,
    sleep: Callable[[float], "asyncio.Future[None] | object"] = asyncio.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> AsyncIterator[str]:
    """Yield SSE text until the order is final or the stream's lifetime is up.

    `read` computes the order's current state (blocking DB work: the caller wraps it so it
    runs in a thread). `last_event_id` is what a reconnecting browser already saw.
    """
    started = monotonic()
    last_ping = started
    seen = last_event_id
    yield "retry: 1000\n\n"  # if we close, EventSource waits 1 s, then reconnects
    while True:
        order = await run_in_threadpool(read)
        key = event_key(order)
        if key != seen:
            seen = key
            yield status_event(order, now())
        if order.status in FINAL:
            yield format_event("done", {"status": order.status})
            return
        elapsed = monotonic() - started
        if elapsed >= max_s:
            yield format_event("reconnect", {})
            return
        if monotonic() - last_ping >= ping_s:
            last_ping = monotonic()
            yield ": ping\n\n"
        await sleep(poll_s)  # type: ignore[misc]


class OrderReader:
    """Reads one order's current state with its OWN database session, for the stream's loop.

    The request-scoped session is closed when the endpoint returns, which is before a
    streaming body finishes. Each read ends its transaction so nothing sits open between polls.
    """

    def __init__(self, user_id: uuid.UUID, order_id: str):
        self.user_id = user_id
        self.order_id = order_id
        self.session: Session = get_sessionmaker()()

    def __call__(self) -> OrderOut:
        try:
            user = self.session.get(User, self.user_id)
            if user is None:
                raise LookupError("user is gone")
            return order_service.track_order(self.session, user, clock.now(), self.order_id)
        finally:
            self.session.rollback()  # end the read transaction

    def close(self) -> None:
        self.session.close()


@router.get("/api/orders/{order_id}/events")
async def order_events(
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    now: Annotated[datetime, Depends(utc_now)],
) -> StreamingResponse:
    """Stream status changes of the caller's OWN order (anyone else's is a 404)."""
    # Ownership and existence are checked BEFORE the stream starts, so a wrong id is a normal
    # JSON 404 (DomainError ORDER_NOT_FOUND), not a stream that opens and says nothing.
    await run_in_threadpool(order_service.track_order, db, user, now, order_id)
    settings = get_settings()
    read = OrderReader(user.id, order_id)

    async def body() -> AsyncIterator[str]:
        try:
            async for chunk in track_stream(
                read,
                last_event_id=request.headers.get("last-event-id"),
                poll_s=settings.tracking_poll_s,
                max_s=settings.tracking_stream_max_s,
                ping_s=settings.tracking_ping_s,
            ):
                yield chunk
        finally:
            read.close()

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )

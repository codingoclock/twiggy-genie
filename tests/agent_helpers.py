"""Test doubles and helpers for the Genie agent tests.

FakeChain replaces the LLM with a SCRIPT: a function that, given the messages so far,
decides what the "model" says next. Everything else (MCP client, MCP tools, services,
database, gate, state machine) is the real thing.
"""

import json
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.agent import store
from app.agent.events import Event
from app.agent.genie import run_turn
from app.agent.llm import (
    AllModelsFailed,
    Attempt,
    AttemptStart,
    LLMEvent,
    LLMResult,
    TextDelta,
    ToolCall,
)
from app.agent.mcp_client import McpToolClient
from app.models import ChatSession, User
from app.services.tokens import create_token
from tests.conftest import FROZEN_NOW


@dataclass
class Reply:
    """What the scripted model says: some text and/or tool calls."""

    text: str = ""
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


Script = Callable[[list[dict[str, Any]], int], Reply]


def tool_messages(messages: list[dict[str, Any]], name_part: str = "") -> list[dict[str, Any]]:
    """Parsed JSON of every tool result in the conversation (optionally those containing a key)."""
    out = []
    for m in messages:
        if m["role"] == "tool":
            try:
                body = json.loads(m["content"])
            except json.JSONDecodeError:
                continue  # an older result that shrink_old_results trimmed
            if not name_part or name_part in body:
                out.append(body)
    return out


def last_with(messages: list[dict[str, Any]], key: str) -> dict[str, Any]:
    found = tool_messages(messages, key)
    assert found, f"no tool result with {key!r}"
    return found[-1]


class FakeChain:
    """Same interface as LLMChain.complete, driven by a script. Records every call."""

    def __init__(self, script: Script, fail_all: bool = False):
        self.script = script
        self.fail_all = fail_all
        self.calls: list[list[dict[str, Any]]] = []
        self.counter = 0

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        recorder: Any = None,
        step: int = 0,
    ) -> Iterator[LLMEvent]:
        self.calls.append(list(messages))
        yield AttemptStart("fake", "scripted", 1)
        if self.fail_all:
            raise AllModelsFailed([Attempt("fake", "scripted", False, "timeout", 20000)])
        reply = self.script(messages, step)
        if reply.text:
            yield TextDelta(reply.text)
        calls = []
        for name, args in reply.calls:
            self.counter += 1
            calls.append(ToolCall(f"call_{self.counter}", name, json.dumps(args)))
        yield LLMResult(reply.text, calls, "fake", "scripted", 5, 100, 20, [], True)


@dataclass
class Chat:
    """A user, a session and a way to say things to Genie."""

    db: Session
    user: User
    session: ChatSession
    token: str
    chain: Any
    mcp_app: Any = None  # optional ASGI wrapper (e.g. a request counter) in front of /mcp

    def say(self, text: str) -> list[Event]:
        self.db.refresh(self.session)
        with McpToolClient(
            self.token, app=self.mcp_app
        ) as mcp:  # one MCP session per turn, like production
            events = list(
                run_turn(
                    self.db, self.user, self.session, text,
                    chain=self.chain, mcp=mcp, now=lambda: FROZEN_NOW,  # type: ignore[arg-type]
                )
            )  # fmt: skip
        self.db.refresh(self.session)
        return events

    @property
    def state(self) -> dict[str, Any]:
        self.db.refresh(self.session)
        return dict(self.session.state)


def make_chat(
    db: Session,
    user: User,
    script: Script | None = None,
    fail_all: bool = False,
    chain: Any = None,
    mcp_app: Any = None,
) -> Chat:
    plain, _ = create_token(db, user.id, "test", FROZEN_NOW, FROZEN_NOW + timedelta(hours=2))
    db.commit()
    session = store.new_session(db, user, FROZEN_NOW)
    chain = chain or FakeChain(script or (lambda m, s: Reply("ok")), fail_all)
    return Chat(db, user, session, plain, chain, mcp_app)


def names(events: list[Event], name: str) -> list[dict[str, Any]]:
    return [e.data for e in events if e.name == name]


def event_names(events: list[Event]) -> list[str]:
    return [e.name for e in events]


def new_uuid() -> uuid.UUID:
    return uuid.uuid4()

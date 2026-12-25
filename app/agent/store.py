"""Chat persistence: sessions, messages, and the shapes the LLM and the UI read back.

Message `content` (jsonb) by role:
  user       {"text": "..."}
  assistant  {"text": "..."|None, "tool_calls": [{"id","name","arguments","extra_content"?}]}
  tool       {"tool_call_id","name","text": <compact JSON for the LLM>,
              "ok","error_code","summary","ms"}  (the last four are for the UI trace only)

EVERY query filters by user_id (directly or through the session), so one user can never
read or continue another user's conversation.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent import policy
from app.models import AuditEvent, ChatMessage, ChatSession, User


def new_session(db: Session, user: User, now: datetime) -> ChatSession:
    row = ChatSession(user_id=user.id, state=policy.new_state(), created_at=now, updated_at=now)
    db.add(row)
    db.commit()
    return row


def latest_session(db: Session, user: User, now: datetime) -> ChatSession:
    """The user's most recently used session, or a fresh one."""
    row = db.scalar(
        select(ChatSession)
        .where(ChatSession.user_id == user.id)
        .order_by(ChatSession.updated_at.desc())
        .limit(1)
    )
    return row or new_session(db, user, now)


def get_session(db: Session, user: User, session_id: uuid.UUID) -> ChatSession | None:
    """A session ONLY if it belongs to this user (None for someone else's: no 'forbidden')."""
    return db.scalar(
        select(ChatSession).where(ChatSession.id == session_id, ChatSession.user_id == user.id)
    )


def add_message(
    db: Session,
    session: ChatSession,
    role: str,
    content: dict[str, Any],
    now: datetime,
    model: str | None = None,
) -> ChatMessage:
    row = ChatMessage(
        session_id=session.id, role=role, content=content, model=model, created_at=now
    )
    db.add(row)
    session.updated_at = now
    db.commit()
    return row


def append_to_last_assistant(db: Session, session: ChatSession, extra: str) -> None:
    """Add text to the newest assistant message (a correction that was streamed after it)."""
    row = next((r for r in reversed(all_messages(db, session)) if r.role == "assistant"), None)
    if row is not None:
        row.content = {**row.content, "text": (row.content.get("text") or "") + extra}
        db.commit()


def save_state(db: Session, session: ChatSession, state: dict[str, Any]) -> None:
    session.state = state  # a NEW dict each time, so SQLAlchemy sees the change
    db.commit()


def all_messages(db: Session, session: ChatSession) -> list[ChatMessage]:
    return list(
        db.scalars(
            select(ChatMessage)
            .where(ChatMessage.session_id == session.id)
            .order_by(ChatMessage.created_at, ChatMessage.id)
        )
    )


def to_llm_message(row: ChatMessage) -> dict[str, Any]:
    """A stored row -> the OpenAI-format message the provider expects."""
    c = row.content
    if row.role == "user":
        return {"role": "user", "content": c["text"]}
    if row.role == "assistant":
        message: dict[str, Any] = {"role": "assistant", "content": c.get("text") or ""}
        if c.get("tool_calls"):
            message["tool_calls"] = [
                {
                    "id": t["id"],
                    "type": "function",
                    "function": {"name": t["name"], "arguments": t["arguments"]},
                    **({"extra_content": t["extra_content"]} if t.get("extra_content") else {}),
                }
                for t in c["tool_calls"]
            ]
        return message
    return {"role": "tool", "tool_call_id": c["tool_call_id"], "content": c["text"]}


def recent_chat_messages(db: Session, session: ChatSession, now_count: int) -> list[dict[str, Any]]:
    """The last `now_count` messages as LLM messages (trimming to a safe start is separate)."""
    rows = all_messages(db, session)[-now_count:] if now_count > 0 else []
    return [to_llm_message(r) for r in rows]


def messages_for_ui(db: Session, session: ChatSession) -> list[dict[str, Any]]:
    """The whole conversation as the page shows it: bubbles plus tool-trace chips."""
    out: list[dict[str, Any]] = []
    tool_rows: dict[str, dict[str, Any]] = {}
    rows = all_messages(db, session)
    for r in rows:
        if r.role == "tool":
            tool_rows[r.content["tool_call_id"]] = r.content
    for r in rows:
        c = r.content
        if r.role == "user":
            out.append({"role": "user", "text": c["text"]})
        elif r.role == "assistant":
            chips = []
            for t in c.get("tool_calls") or []:
                res = tool_rows.get(t["id"], {})
                chips.append(
                    {
                        "name": t["name"],
                        "arguments": t["arguments"],
                        "ok": res.get("ok", True),
                        "error_code": res.get("error_code"),
                        "summary": res.get("summary", ""),
                        "ms": res.get("ms"),
                    }
                )
            out.append(
                {"role": "assistant", "text": c.get("text") or "", "tools": chips, "model": r.model}
            )
    return out


def recent_message_count(db: Session, user: User, since: datetime) -> int:
    """User chat messages since `since`: the DB-based rate limit (like the eval token one)."""
    return (
        db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.user_id == user.id,
                AuditEvent.type == "chat_message",
                AuditEvent.created_at >= since,
            )
        )
        or 0
    )

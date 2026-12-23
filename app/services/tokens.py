"""API token lifecycle: create, look up, revoke. Time is always passed in as `now`."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core.security import generate_api_token, hash_token
from app.models import ApiToken, User

# last_used_at is only rewritten this often, so a busy MCP client doesn't
# turn every request into a database write.
LAST_USED_THROTTLE = timedelta(minutes=5)


def create_token(
    db: Session, user_id: uuid.UUID, label: str, now: datetime, expires_at: datetime | None
) -> tuple[str, ApiToken]:
    """Create a token. Returns (plain, row). The plain value exists only in this return."""
    plain, token_hash, prefix = generate_api_token()
    row = ApiToken(
        user_id=user_id,
        token_hash=token_hash,
        token_prefix=prefix,
        label=label,
        created_at=now,
        expires_at=expires_at,
    )
    db.add(row)
    db.flush()
    return plain, row


def parse_bearer(header_value: str | None) -> str | None:
    """Pull the token out of an 'Authorization: Bearer <token>' header value, else None.

    ONE parser for REST and MCP, so the two doors can never disagree about what a
    valid-looking header is.
    """
    scheme, _, value = (header_value or "").partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return None


def authenticate_bearer(db: Session, header_value: str | None, now: datetime) -> User | None:
    """Authorization header value -> the user it belongs to, or None for ANY failure.

    Missing header, wrong scheme, unknown / revoked / expired token all return the same
    None, so callers cannot (and need not) tell why.
    """
    token = parse_bearer(header_value)
    return find_user_for_token(db, token, now) if token else None


def find_user_for_token(db: Session, plain: str, now: datetime) -> User | None:
    """Return the user owning a live token, or None (unknown, revoked or expired)."""
    row = db.scalar(
        select(ApiToken).where(
            ApiToken.token_hash == hash_token(plain),
            ApiToken.revoked_at.is_(None),
            or_(ApiToken.expires_at.is_(None), ApiToken.expires_at > now),
        )
    )
    if row is None:
        return None
    # Conditional UPDATE: only touches the row if the last write is old enough.
    db.execute(
        update(ApiToken)
        .where(
            ApiToken.id == row.id,
            or_(ApiToken.last_used_at.is_(None), ApiToken.last_used_at < now - LAST_USED_THROTTLE),
        )
        .values(last_used_at=now)
    )
    db.commit()
    return db.get(User, row.user_id)


def revoke_token(db: Session, user_id: uuid.UUID, token_id: uuid.UUID, now: datetime) -> bool:
    """Revoke a token ONLY if it belongs to user_id. False means 'not found' (never 'forbidden')."""
    row = db.scalar(select(ApiToken).where(ApiToken.id == token_id, ApiToken.user_id == user_id))
    if row is None:
        return False
    if row.revoked_at is None:
        row.revoked_at = now
    db.commit()
    return True


def list_tokens(db: Session, user_id: uuid.UUID) -> list[ApiToken]:
    return list(
        db.scalars(
            select(ApiToken)
            .where(ApiToken.user_id == user_id, ApiToken.revoked_at.is_(None))
            .order_by(ApiToken.created_at.desc())
        )
    )

"""Small audit-log writers shared by services and the MCP layer."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditEvent, User

IST = ZoneInfo("Asia/Kolkata")


def record_injection_flags(
    db: Session, user: User, restaurant_ids: list[str], now: datetime
) -> list[str]:
    """Audit restaurants whose description tripped the injection scanner.

    At most ONE 'injection_flagged' row per restaurant per IST day: the same few
    restaurants would otherwise be logged on every search and drown the audit log.
    (Two requests racing can both insert; that only costs a duplicate row, it is spam
    control, not a security control.) Returns the ids actually written.
    """
    if not restaurant_ids:
        return []
    day_start = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    already = set(
        db.scalars(
            select(AuditEvent.payload["restaurant_id"].astext).where(
                AuditEvent.type == "injection_flagged",
                AuditEvent.created_at >= day_start,
                AuditEvent.payload["restaurant_id"].astext.in_(restaurant_ids),
            )
        )
    )
    new_ids = sorted(set(restaurant_ids) - already)
    for rid in new_ids:
        # created_at comes from `now` (not the DB clock) so the once-a-day rule is testable.
        db.add(
            AuditEvent(
                user_id=user.id,
                type="injection_flagged",
                payload={"restaurant_id": rid},
                created_at=now,
            )
        )
    if new_ids:
        db.commit()
    return new_ids

"""Wipe ALL history of the 3 demo accounts; keep the accounts, profiles and passwords.

Run:  uv run python scripts/reset_demo_history.py          (dry run: counts only, changes nothing)
      uv run python scripts/reset_demo_history.py --yes    (asks you to type RESET, then deletes)

WHY a script and not SQL by hand: the delete order matters (children first), everything must
happen in ONE transaction (all or nothing), and the targets must be picked by two independent
checks so a typo can never wipe a real user.

It only DELETES rows from history tables. It never writes to `users`, so the profile and
`password_hash` cannot change; the script proves it by comparing the hashes before and after.
"""

import argparse
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# `python scripts/x.py` puts scripts/ on sys.path, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import Delete, Engine, create_engine, delete, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.models import (  # noqa: E402
    ApiToken,
    AuditEvent,
    Cart,
    CartItem,
    ChatMessage,
    ChatSession,
    Order,
    OrderPreview,
    User,
)

DEMO_EMAILS = ("demo.veg@twiggy.test", "demo.jain@twiggy.test", "demo.nonveg@twiggy.test")
# Children first: a table is listed before the table it points to.
TABLES = (
    "cart_items",
    "carts",
    "chat_messages",
    "chat_sessions",
    "orders",
    "order_previews",
    "api_tokens",
    "audit_events",
)


class ResetAborted(Exception):
    """A safety guard stopped the reset before it changed anything."""


def find_demo_users(db: Session) -> list[User]:
    """Users where the flag AND one of the 3 exact emails match. Anything but 3 -> abort."""
    users = list(
        db.scalars(
            select(User)
            .where(User.is_demo_user.is_(True), User.email.in_(DEMO_EMAILS))
            .order_by(User.email)
        )
    )
    if len(users) != len(DEMO_EMAILS):
        raise ResetAborted(f"expected exactly {len(DEMO_EMAILS)} demo users, found {len(users)}")
    return users


def _count(db: Session, table: str, user: User) -> int:
    """How many rows of `table` belong to `user` (cart items and messages go via their parent)."""
    uid = user.id
    if table == "cart_items":
        q = select(func.count()).select_from(CartItem).join(Cart).where(Cart.user_id == uid)
    elif table == "chat_messages":
        q = (
            select(func.count())
            .select_from(ChatMessage)
            .join(ChatSession, ChatMessage.session_id == ChatSession.id)
            .where(ChatSession.user_id == uid)
        )
    else:
        model: Any = {
            "carts": Cart,
            "chat_sessions": ChatSession,
            "orders": Order,
            "order_previews": OrderPreview,
            "api_tokens": ApiToken,
            "audit_events": AuditEvent,
        }[table]
        q = select(func.count()).select_from(model).where(model.user_id == uid)
    return db.scalar(q) or 0


def count_history(db: Session, users: list[User]) -> dict[str, dict[str, int]]:
    """{email: {table: rows}} for all 8 history tables."""
    return {u.email: {t: _count(db, t, u) for t in TABLES} for u in users}


def _delete_statements(user_ids: list) -> list[Delete]:
    """The 8 deletes, in the order that respects the foreign keys."""
    carts = select(Cart.id).where(Cart.user_id.in_(user_ids))
    sessions = select(ChatSession.id).where(ChatSession.user_id.in_(user_ids))
    return [
        delete(CartItem).where(CartItem.cart_id.in_(carts)),
        delete(Cart).where(Cart.user_id.in_(user_ids)),
        delete(ChatMessage).where(ChatMessage.session_id.in_(sessions)),
        delete(ChatSession).where(ChatSession.user_id.in_(user_ids)),
        delete(Order).where(Order.user_id.in_(user_ids)),  # before previews: orders point at them
        delete(OrderPreview).where(OrderPreview.user_id.in_(user_ids)),
        delete(ApiToken).where(ApiToken.user_id.in_(user_ids)),
        delete(AuditEvent).where(AuditEvent.user_id.in_(user_ids)),
    ]


def password_hashes(db: Session, users: list[User]) -> dict[str, str | None]:
    rows = db.execute(
        select(User.email, User.password_hash).where(User.id.in_([u.id for u in users]))
    )
    return {email: pw for email, pw in rows}


def execute_reset(engine: Engine) -> tuple[dict[str, dict[str, int]], bool]:
    """Delete everything in ONE transaction. Returns (after-counts, passwords unchanged)."""
    with Session(engine) as db, db.begin():  # any error inside -> rollback of ALL steps
        users = find_demo_users(db)
        before = password_hashes(db, users)
        for statement in _delete_statements([u.id for u in users]):
            db.execute(statement)
    with Session(engine) as db:
        users = find_demo_users(db)
        return count_history(db, users), password_hashes(db, users) == before


def print_counts(counts: dict[str, dict[str, int]]) -> None:
    for email, per_table in counts.items():
        print(f"  {email}")
        for table, n in per_table.items():
            print(f"    {table:<15} {n}")


def host_of(url: str) -> str:
    """Host only: never the user name or password in the URL."""
    return urlsplit(url).hostname or "(unknown host)"


def run(engine: Engine, host: str, yes: bool, no_confirm: bool) -> int:
    with Session(engine) as db:
        try:
            users = find_demo_users(db)
        except ResetAborted as exc:
            print(f"ABORT: {exc}")
            return 2
        counts = count_history(db, users)
    print(f"database host: {host}")
    print("rows that exist now (a dry run deletes nothing):" if not yes else "rows to delete:")
    print_counts(counts)
    if not yes:
        print("DRY RUN: nothing changed. Add --yes to delete.")
        return 0
    if not no_confirm and input("Type RESET to delete these rows: ").strip() != "RESET":
        print("Cancelled: nothing changed.")
        return 1
    after, unchanged = execute_reset(engine)
    print("after the reset:")
    print_counts(after)
    all_zero = all(n == 0 for per in after.values() for n in per.values())
    print("all counts are 0" if all_zero else "WARNING: some counts are not 0")
    print("passwords unchanged" if unchanged else "WARNING: a password hash changed")
    return 0 if all_zero and unchanged else 3


def main() -> int:
    parser = argparse.ArgumentParser(description="Wipe the history of the 3 demo accounts")
    parser.add_argument("--yes", action="store_true", help="really delete (default: dry run)")
    parser.add_argument("--no-confirm", action="store_true", help="skip the RESET prompt (tests)")
    args = parser.parse_args()
    url = get_settings().database_url
    engine = create_engine(url, poolclass=NullPool, connect_args={"prepare_threshold": None})
    return run(engine, host_of(url), args.yes, args.no_confirm)


if __name__ == "__main__":
    sys.exit(main())

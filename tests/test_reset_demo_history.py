"""scripts/reset_demo_history.py: wipes demo-account history and nothing else.

Runs on the TEST database only (the `engine` fixture refuses the production one).
"""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    Cart,
    ChatMessage,
    ChatSession,
    Order,
    User,
)
from app.services.cart import add_to_cart
from app.services.orders import place_order, preview_order
from app.services.tokens import create_token
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user

spec = importlib.util.spec_from_file_location(
    "reset_demo_history", Path(__file__).parent.parent / "scripts" / "reset_demo_history.py"
)
assert spec and spec.loader
reset = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reset)

HASH = "$argon2id$v=19$m=65536,t=3,p=4$test-hash-"


def give_history(db: Session, user: User) -> None:
    """One placed order (+its preview), a cart with 2 items, a chat, a token, 2 audit rows."""
    add_to_cart(db, user, NOW, "D0001", qty=1, replace_cart=True)
    placed = preview_order(db, user, NOW)
    place_order(db, user, NOW, placed.confirmation_id)
    add_to_cart(db, user, NOW, "D0001", qty=1, replace_cart=True)
    add_to_cart(db, user, NOW, "D0002", qty=2)
    chat = ChatSession(user_id=user.id, state={}, created_at=NOW, updated_at=NOW)
    db.add(chat)
    db.flush()
    db.add_all(
        [ChatMessage(session_id=chat.id, role="user", content={"text": "hi"}, created_at=NOW)] * 0
    )
    for i in range(3):
        db.add(ChatMessage(session_id=chat.id, role="user", content={"text": f"m{i}"}))
    create_token(db, user.id, "t", NOW, None)
    db.add_all([AuditEvent(user_id=user.id, type="x", payload={}) for _ in range(2)])
    db.commit()


def make_demo(db: Session, email: str) -> User:
    user = make_user(db, email=email)
    user.is_demo_user = True
    user.password_hash = HASH + email
    db.commit()
    return user


@pytest.fixture
def world(db: Session):
    """3 demo users, a normal user and an eval user, all with history."""
    demos = [make_demo(db, e) for e in reset.DEMO_EMAILS]
    normal = make_user(db, email="normal@example.com")
    evaluser = make_user(db, email="eval-1@eval.test")
    evaluser.is_eval_user = True
    db.commit()
    for u in [*demos, normal, evaluser]:
        give_history(db, u)
    return demos, normal, evaluser


def row_counts(db: Session, user: User) -> dict[str, int]:
    db.expire_all()
    return reset.count_history(db, [user])[user.email]


def profile(db: Session, user: User) -> tuple:
    db.expire_all()
    u = db.get(User, user.id)
    return (u.email, u.name, u.city, u.diet, u.allergens, u.default_budget, u.lat, u.lng,
            u.password_hash, u.is_demo_user)  # fmt: skip


def test_a_dry_run_changes_nothing(db, engine, world, capsys) -> None:
    demos, _, _ = world
    before = [row_counts(db, u) for u in demos]
    assert reset.run(engine, "testhost", yes=False, no_confirm=False) == 0
    assert [row_counts(db, u) for u in demos] == before
    assert all(n > 0 for n in before[0].values())  # the fixture really made all 8 kinds of rows
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "testhost" in out and "@" not in out.split("host:")[1].split()[0]


def test_reset_empties_the_demo_users_and_nothing_else(db, engine, world, capsys) -> None:
    demos, normal, evaluser = world
    kept = {u.email: row_counts(db, u) for u in (normal, evaluser)}
    profiles = [profile(db, u) for u in demos]
    totals = {m: db.scalar(select(func.count()).select_from(m)) for m in (User, Cart, Order)}

    assert reset.run(engine, "testhost", yes=True, no_confirm=True) == 0

    for u in demos:
        assert set(row_counts(db, u).values()) == {0}
    for u in (normal, evaluser):
        assert row_counts(db, u) == kept[u.email]  # exact counts, all 8 tables
    assert [profile(db, u) for u in demos] == profiles  # profile AND password_hash unchanged
    assert db.scalar(select(func.count()).select_from(User)) == totals[User]  # no user deleted
    assert db.scalar(select(func.count()).select_from(Cart)) == totals[Cart] - 3
    assert db.scalar(select(func.count()).select_from(Order)) == totals[Order] - 3
    assert "passwords unchanged" in capsys.readouterr().out


def test_a_second_run_reports_zeros_and_changes_nothing(db, engine, world, capsys) -> None:
    demos, normal, _ = world
    reset.run(engine, "testhost", yes=True, no_confirm=True)
    kept = row_counts(db, normal)
    capsys.readouterr()
    assert reset.run(engine, "testhost", yes=True, no_confirm=True) == 0
    out = capsys.readouterr().out
    assert "all counts are 0" in out and "passwords unchanged" in out
    assert row_counts(db, normal) == kept
    assert all(set(row_counts(db, u).values()) == {0} for u in demos)


def test_it_aborts_unless_exactly_three_users_match(db, engine, world, capsys) -> None:
    demos, normal, _ = world
    demos[0].is_demo_user = False  # the flag no longer matches: only 2 users found
    db.commit()
    before = row_counts(db, demos[1])
    assert reset.run(engine, "testhost", yes=True, no_confirm=True) == 2
    assert "ABORT" in capsys.readouterr().out
    assert row_counts(db, demos[1]) == before and row_counts(db, normal)["orders"] == 1


def test_a_demo_flag_on_a_wrong_email_does_not_count(db, engine, world) -> None:
    _, normal, _ = world
    normal.is_demo_user = True  # flagged, but not one of the 3 addresses
    db.commit()
    # 3 real demo users + a flagged stranger: the stranger is NOT a target, so still exactly 3
    assert [u.email for u in reset.find_demo_users(db)] == sorted(reset.DEMO_EMAILS)
    assert reset.run(engine, "testhost", yes=True, no_confirm=True) == 0
    assert row_counts(db, normal)["orders"] == 1


def test_a_wrong_confirmation_deletes_nothing(db, engine, world, monkeypatch) -> None:
    demos, _, _ = world
    before = row_counts(db, demos[0])
    monkeypatch.setattr("builtins.input", lambda _: "reset please")
    assert reset.run(engine, "testhost", yes=True, no_confirm=False) == 1
    assert row_counts(db, demos[0]) == before


def test_the_host_is_printed_without_credentials() -> None:
    assert reset.host_of("postgresql://user:secret@db.example.com:5432/x") == "db.example.com"


def test_a_failure_rolls_everything_back(db, engine, world, monkeypatch) -> None:
    demos, _, _ = world
    before = [row_counts(db, u) for u in demos]
    real = reset._delete_statements

    def broken(ids):
        statements = real(ids)
        return [*statements[:-1], statements[-1].where(func.nope())]  # last delete fails

    monkeypatch.setattr(reset, "_delete_statements", broken)
    with pytest.raises(Exception):  # noqa: B017
        reset.execute_reset(engine)
    assert [row_counts(db, u) for u in demos] == before  # the earlier deletes were rolled back

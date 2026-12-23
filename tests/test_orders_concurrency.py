"""Two requests race to place the SAME confirmation id: exactly one order may result."""

import threading
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Order, User
from app.services.cart import add_to_cart
from app.services.errors import DomainError
from app.services.orders import place_order, preview_order
from tests.conftest import FROZEN_NOW as NOW
from tests.helpers import make_user


def test_double_submit_creates_exactly_one_order(db, engine) -> None:
    user = make_user(db)
    add_to_cart(db, user, NOW, "D0001")
    confirmation_id = preview_order(db, user, NOW).confirmation_id
    barrier = threading.Barrier(2)  # release both threads at the same moment

    def attempt() -> str:
        with Session(engine) as session:  # each thread has its OWN connection/transaction
            me = session.get(User, user.id)
            barrier.wait()
            try:
                place_order(session, me, NOW, confirmation_id)
                return "placed"
            except DomainError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(f.result() for f in [pool.submit(attempt), pool.submit(attempt)])

    assert results == ["CONFIRMATION_USED", "placed"]
    db.expire_all()
    assert len(db.scalars(select(Order)).all()) == 1


def test_many_concurrent_attempts_still_one_order(db, engine) -> None:
    user = make_user(db)
    add_to_cart(db, user, NOW, "D0001")
    confirmation_id = preview_order(db, user, NOW).confirmation_id
    n = 6
    barrier = threading.Barrier(n)

    def attempt() -> str:
        with Session(engine) as session:
            me = session.get(User, user.id)
            barrier.wait()
            try:
                place_order(session, me, NOW, confirmation_id)
                return "placed"
            except DomainError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=n) as pool:
        results = [f.result() for f in [pool.submit(attempt) for _ in range(n)]]
    assert results.count("placed") == 1
    assert set(results) <= {"placed", "CONFIRMATION_USED"}
    db.expire_all()
    assert len(db.scalars(select(Order)).all()) == 1

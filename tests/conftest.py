"""Shared test fixtures.

- Pure unit tests need no database.
- DB tests use a REAL Postgres (a Neon branch named 'test' locally, a postgres
  service container in CI), selected by TEST_DATABASE_URL. They never touch the
  production database: conftest refuses to run if the two point to the same place.
"""

import os
from collections.abc import Iterator
from urllib.parse import urlsplit

# Settings are read once and cached, so set deterministic test values BEFORE importing app code.
# Real environment variables beat .env, so a developer's .env can't change test behaviour.
os.environ["SESSION_SECRET"] = "test-session-secret-not-for-production"
os.environ["APP_ENV"] = "development"
os.environ["PUBLIC_BASE_URL"] = "http://localhost:8000"
os.environ["SESSION_COOKIE_NAME"] = "twiggy_session"
os.environ["SESSION_MAX_AGE_HOURS"] = "168"
os.environ["EVAL_TOKEN_RATE_LIMIT_PER_MIN"] = "30"
os.environ["EVAL_TOKEN_TTL_HOURS"] = "24"

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import Engine, create_engine, text  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import City, Dish, Restaurant  # noqa: E402

GOOD_ORIGIN = "http://localhost:8000"


def _sqlalchemy_url(url: str) -> str:
    """Accept 'postgresql://' (CI, psql style) and make it a psycopg 3 SQLAlchemy URL."""
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def _identity(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return (parts.hostname or "", parts.path)


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Client with NO database: for tests that override get_db themselves."""
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    url = os.environ.get("TEST_DATABASE_URL") or get_settings().test_database_url
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set (create a Neon 'test' branch)")
    url = _sqlalchemy_url(url)

    # Safety: never run tests against the production database.
    prod = {
        _identity(u)
        for u in (get_settings().database_url, get_settings().migration_database_url)
        if u
    }
    assert _identity(url) not in prod, "TEST_DATABASE_URL points at the production database!"

    cfg = Config("alembic.ini")
    cfg.attributes["url"] = url
    command.upgrade(cfg, "head")

    eng = create_engine(url)
    _seed_small_catalog(eng)
    yield eng
    eng.dispose()


def _seed_small_catalog(eng: Engine) -> None:
    """A tiny fixed catalog (NOT the full seed). Kept across tests; not user-owned."""
    with Session(eng) as s, s.begin():
        s.execute(text("TRUNCATE restaurants, cities RESTART IDENTITY CASCADE"))
        for name, lat, lng in [
            ("Bengaluru", 12.97, 77.59),
            ("Mumbai", 19.06, 72.88),
            ("Delhi", 28.62, 77.21),
            ("Hyderabad", 17.39, 78.48),
            ("Chennai", 13.07, 80.27),
            ("Pune", 18.51, 73.87),
        ]:
            s.add(City(name=name, lat=lat, lng=lng))
        s.flush()
        s.add(
            Restaurant(
                id="R001",
                name="Test Cafe",
                city="Bengaluru",
                cuisine="South Indian",
                description="plain text",
                lat=12.97,
                lng=77.59,
                rating=4.5,
                open_hours="10:00-23:00",
                is_open=True,
                price_band=2,
            )
        )
        s.flush()
        s.add(
            Dish(
                id="D0001",
                restaurant_id="R001",
                name="Dosa",
                veg_type="veg",
                jain_friendly=False,
                spice_level=2,
                allergens=[],
                price=120,
                prep_minutes=10,
                rating=4.2,
            )
        )


@pytest.fixture(autouse=True)
def _clean_user_tables(request: pytest.FixtureRequest) -> None:
    """Empty user-owned tables before each DB test so tests can't affect each other."""
    if "engine" not in request.fixturenames and "db_client" not in request.fixturenames:
        return
    eng: Engine = request.getfixturevalue("engine")
    with eng.begin() as conn:
        conn.execute(text("TRUNCATE users, audit_events RESTART IDENTITY CASCADE"))


@pytest.fixture
def db(engine: Engine) -> Iterator[Session]:
    """A session for arranging/inspecting data directly."""
    with Session(engine) as session:
        yield session


@pytest.fixture
def db_client(engine: Engine) -> Iterator[TestClient]:
    """TestClient whose requests use the real test database."""
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override() -> Iterator[Session]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override
    with TestClient(app, headers={"Origin": GOOD_ORIGIN}) as c:
        yield c
    app.dependency_overrides.clear()

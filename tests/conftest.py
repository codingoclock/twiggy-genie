"""Shared test fixtures.

- Pure unit tests need no database.
- DB tests use a REAL Postgres (a Neon branch named 'test' locally, a postgres
  service container in CI), selected by TEST_DATABASE_URL. They never touch the
  production database: conftest refuses to run if the two point to the same place.
"""

import os
from collections.abc import Iterator
from datetime import UTC, datetime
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
# Commerce settings pinned so tests don't depend on a developer's .env.
for _k, _v in {
    "ETA_SPEED_KMPH": "30",
    "ETA_ROAD_FACTOR": "1.3",
    "ETA_HANDOVER_MIN": "3",
    "DELIVERY_FEE_FLAT": "25",
    "SIM_SPEED": "6",
    "CROSS_CITY_POLICY": "warn",
    "HOURS_POLICY": "advisory",
    "LAST_ORDER_BUFFER_MIN": "15",
    "CONFIRMATION_TTL_MIN": "10",
    "HIGH_VALUE_THRESHOLD": "2000",
    "CART_MAX_QTY_PER_ITEM": "20",
    "SEARCH_DEFAULT_LIMIT": "10",
    "WEATHER_PROVIDER": "fixed",  # tests never call the real weather API
    "WEATHER_FIXED_TEMP_C": "24",
    "WEATHER_FIXED_CODE": "61",
    "LLM_TEMPERATURE": "0",
    "LLM_MAX_TOOL_STEPS": "8",
    "LLM_TIMEOUT_S": "20",
    "CHAT_HISTORY_MAX_MESSAGES": "12",
    "CHAT_RATE_LIMIT_PER_10MIN": "30",
}.items():
    os.environ[_k] = _v

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import Engine, create_engine, text  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.api.deps import utc_now  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import get_db  # noqa: E402
from app.main import app  # noqa: E402
from tests.catalog import seed_catalog  # noqa: E402

GOOD_ORIGIN = "http://localhost:8000"
# Monday 21 Dec 2026, 12:00 in India (06:30 UTC). Every commerce test uses this instant.
FROZEN_NOW = datetime(2026, 12, 21, 6, 30, tzinfo=UTC)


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
    """The fixed test catalog (see tests/catalog.py). Not user-owned, kept across tests."""
    with Session(eng) as s, s.begin():
        s.execute(text("TRUNCATE restaurants, cities RESTART IDENTITY CASCADE"))
        seed_catalog(s)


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


class Clock:
    """Mutable frozen clock: tests move `now` forward to test expiry and order progress."""

    now = FROZEN_NOW


@pytest.fixture
def clock() -> Clock:
    Clock.now = FROZEN_NOW
    return Clock()


@pytest.fixture
def db_client(engine: Engine, clock: Clock) -> Iterator[TestClient]:
    """TestClient whose requests use the real test database."""
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override() -> Iterator[Session]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override
    app.dependency_overrides[utc_now] = lambda: clock.now
    with TestClient(app, headers={"Origin": GOOD_ORIGIN}) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def mcp_url(engine: Engine, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A REAL uvicorn server (in a thread, random port) serving the whole app, incl. /mcp.

    WHY a real server and not TestClient: the MCP tests use the official MCP client over
    real HTTP, exactly like Claude Desktop or a grader's script would. The server talks
    to the test database and the frozen clock, so expiry/order progress are testable.
    """
    import threading
    import time

    import uvicorn

    from app.mcp import auth as mcp_auth
    from app.mcp import runtime as mcp_runtime

    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(mcp_runtime, "get_sessionmaker", lambda: factory)
    monkeypatch.setattr(mcp_auth, "get_sessionmaker", lambda: factory)
    monkeypatch.setattr(mcp_runtime, "now", lambda: clock.now)

    # Non-MCP routes (e.g. /api/health) must also use the TEST database. Without this they
    # build an engine from DATABASE_URL: CI has none (500), and a laptop's .env would point
    # the test at the production database.
    def override() -> Iterator[Session]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override

    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started:
        assert time.time() < deadline, "uvicorn did not start"
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)
    app.dependency_overrides.clear()


@pytest.fixture
def agent_env(engine: Engine, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Point the IN-PROCESS MCP server (tools, bearer auth, clock) at the test database.

    The agent talks to our MCP ASGI app directly (no network), so there is no server to
    start: patching these three names is all it takes.
    """
    from app.mcp import auth as mcp_auth
    from app.mcp import runtime as mcp_runtime

    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(mcp_runtime, "get_sessionmaker", lambda: factory)
    monkeypatch.setattr(mcp_auth, "get_sessionmaker", lambda: factory)
    monkeypatch.setattr(mcp_runtime, "now", lambda: clock.now)
    yield


@pytest.fixture
def logged_in(db_client: TestClient, agent_env: None) -> TestClient:
    """A TestClient with a logged-in user (cookie kept); MCP is pointed at the test DB."""
    form = {
        "email": "chat@example.com", "password": "password123", "name": "Chatty",
        "city": "Bengaluru", "address_text": "12 Test Street", "diet": "veg", "default_budget": "",
    }  # fmt: skip
    assert db_client.post("/signup", data=form).status_code in (200, 303)
    return db_client

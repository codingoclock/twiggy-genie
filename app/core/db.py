"""Database engine and session dependency.

WHY NullPool + prepare_threshold=None:
- DATABASE_URL is Neon's pooled host (PgBouncer in transaction mode). That
  pooler hands a different server connection to each transaction, so
  server-side prepared statements (psycopg's default after a few uses) break.
  prepare_threshold=None turns them off.
- Serverless functions (Vercel) are short-lived and many can run at once.
  Holding a SQLAlchemy pool inside each one just wastes connections, so
  NullPool opens a connection per use and closes it; PgBouncer does the pooling.
"""

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

engine = create_engine(
    get_settings().database_url,
    poolclass=NullPool,
    connect_args={"prepare_threshold": None},
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

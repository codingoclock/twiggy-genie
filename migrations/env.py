"""Alembic environment.

WHY a separate URL: migrations use MIGRATION_DATABASE_URL (Neon DIRECT host).
DDL and session-level features don't work reliably through PgBouncer's
transaction pooler. The URL comes from settings, never hard-coded.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Autogenerate compares the DB against these models (always review the output!).
target_metadata = Base.metadata


def get_url() -> str:
    """Tests pass their own URL via config.attributes; otherwise use settings."""
    return config.attributes.get("url") or get_settings().migration_database_url


def run_migrations_offline() -> None:
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(get_url(), poolclass=NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

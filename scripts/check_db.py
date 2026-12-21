"""Check both Neon connections. Prints only status, never URLs or messages.

WHY: error messages from psycopg can contain the connection string (with the
password), so on failure we print just the exception class name.
"""

import sys
import time
from pathlib import Path

import psycopg

# Running `python scripts/x.py` puts scripts/ on sys.path, not the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings  # noqa: E402


def raw_url(sqlalchemy_url: str) -> str:
    """psycopg wants 'postgresql://', SQLAlchemy uses 'postgresql+psycopg://'."""
    return sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://", 1)


def check(label: str, url: str, pooled: bool) -> bool:
    start = time.perf_counter()
    try:
        # Pooled host = PgBouncer transaction mode: no prepared statements.
        kwargs = {"prepare_threshold": None} if pooled else {}
        with psycopg.connect(raw_url(url), connect_timeout=15, **kwargs) as conn:
            row = conn.execute("select version(), current_database(), now()").fetchone()
        assert row is not None
        major = row[0].split()[1].split(".")[0]
        ms = (time.perf_counter() - start) * 1000
        print(f"{label}: OK  postgres={major}  db={row[1]}  round_trip={ms:.0f}ms")
        return True
    except Exception as exc:  # noqa: BLE001 - deliberately print class only
        print(f"{label}: FAIL  error={type(exc).__name__}")
        return False


def main() -> int:
    s = get_settings()
    results = [
        check("pooled", s.database_url, pooled=True),
        check("direct", s.migration_database_url, pooled=False),
    ]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

"""`.env.example` must list every setting the app reads, and hold no real secret values."""

import re
from pathlib import Path

from app.core.config import Settings

EXAMPLE = Path(".env.example").read_text()
KEYS = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", EXAMPLE, re.MULTILINE))
SECRET_NAMES = ("KEY", "SECRET", "PASSWORD", "DATABASE_URL")


def test_every_setting_is_listed_in_env_example() -> None:
    fields = {name.upper() for name in Settings.model_fields}
    assert fields - KEYS == set(), "add these to .env.example"


def test_env_example_lists_nothing_the_app_does_not_read() -> None:
    fields = {name.upper() for name in Settings.model_fields}
    assert KEYS - fields == set(), "stale names in .env.example"


def test_env_example_holds_no_secret_values() -> None:
    for line in EXAMPLE.splitlines():
        name, _, value = line.partition("=")
        if not name.isupper() or not any(s in name for s in SECRET_NAMES):
            continue
        # empty, or an obvious placeholder like USER:PASSWORD@HOST
        assert value == "" or "USER:" in value or "HOST" in value, name
        assert not re.search(r"(gsk_|AIza|sk-or-|tg_)[A-Za-z0-9_-]{10,}", value), name

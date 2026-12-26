"""The app must import only packages that PRODUCTION installs.

WHY: in L8 the live site returned 500 on every URL because `app/services/weather.py` imported
`httpx`, which is only a DEV dependency (production ships `httpx2`). Every test passed, since
dev packages are installed locally. This test fails on that whole class of mistake.
"""

import ast
import tomllib
from pathlib import Path

# Packages that exist only in [dependency-groups].dev (or are dev tools).
DEV_ONLY = {"pytest", "httpx", "ruff", "mypy", "pre_commit", "jsonschema"}


def _dev_group_names() -> set[str]:
    data = tomllib.loads(Path("pyproject.toml").read_text())
    names = set()
    for spec in data["dependency-groups"]["dev"]:
        name = spec.split(">")[0].split("=")[0].split("<")[0].strip()
        names.add(name.replace("-", "_"))
    return names


def test_the_dev_only_list_matches_pyproject() -> None:
    assert _dev_group_names() == DEV_ONLY


def test_app_code_never_imports_a_dev_only_package() -> None:
    offenders = []
    for path in Path("app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module.split(".")[0]]
            offenders += [f"{path}: {n}" for n in names if n in DEV_ONLY]
    assert not offenders, offenders

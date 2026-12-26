"""ARCHITECTURE.md must not rot: every `file.py::name` it cites has to exist in the code."""

import re
from pathlib import Path

DOC = Path("ARCHITECTURE.md").read_text()
REFERENCE = re.compile(r"`((?:[\w./-]+/)?[\w-]+\.py)::(\w+)`")


def _find_file(name: str) -> Path | None:
    direct = Path(name)
    if direct.exists():
        return direct
    # the doc sometimes writes only the file name ("guardrails.py::...")
    for root in ("app", "evals", "scripts"):
        hits = list(Path(root).rglob(Path(name).name))
        if hits:
            return hits[0]
    return None


def test_every_file_and_function_cited_exists() -> None:
    refs = REFERENCE.findall(DOC)
    assert len(refs) >= 20, "the doc should cite real code"
    missing: list[str] = []
    for filename, symbol in refs:
        path = _find_file(filename)
        if path is None:
            missing.append(f"{filename} (file)")
            continue
        source = path.read_text()
        defined = re.search(
            rf"^\s*(?:async\s+)?(?:def|class)\s+{symbol}\b|^{symbol}\s*[:=]", source, re.M
        )
        if not defined:
            missing.append(f"{filename}::{symbol}")
    assert not missing, missing


def test_the_doc_has_every_required_section_and_diagram() -> None:
    for heading in (
        "## 1. Overview", "## 2. Diagrams", "## 3. Request flows", "## 4. Data model",
        "## 5. Safety model", "## 6. Trade-offs and decisions", "## 7. Limits",
        "## 8. Operations",
    ):  # fmt: skip
        assert heading in DOC, heading
    assert DOC.count("```mermaid") >= 3  # components, sequence, ER
    assert "erDiagram" in DOC and "sequenceDiagram" in DOC


def test_the_er_diagram_names_every_table() -> None:
    from app.models import Base

    for table in Base.metadata.tables:
        assert table in DOC, f"{table} is missing from ARCHITECTURE.md"

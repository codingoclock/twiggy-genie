"""scripts/fetch_data.py: safe extraction and checksum, with no network (synthetic zips)."""

import hashlib
import importlib.util
import zipfile
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "fetch_data", Path(__file__).parent.parent / "scripts" / "fetch_data.py"
)
assert SPEC and SPEC.loader
fetch_data = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch_data)


def make_zip(path: Path, names: list[str]) -> None:
    with zipfile.ZipFile(path, "w") as z:
        for name in names:
            z.writestr(name, f"content of {name}")


def test_extracts_the_six_files_flat(tmp_path) -> None:
    z = tmp_path / "d.zip"
    make_zip(z, [f"twiggy_genie_v1/{n}" for n in sorted(fetch_data.EXPECTED_FILES)])
    out = tmp_path / "data"
    written = fetch_data.extract_flat(z, out)
    assert set(written) == fetch_data.EXPECTED_FILES
    assert {p.name for p in out.iterdir()} == fetch_data.EXPECTED_FILES  # flattened, no subfolder


def test_ignores_unexpected_and_path_escaping_members(tmp_path) -> None:
    """Zip slip: a member named ../evil.txt must never be written anywhere."""
    z = tmp_path / "d.zip"
    make_zip(z, [*sorted(fetch_data.EXPECTED_FILES), "../evil.txt", "twiggy_genie_v1/extra.txt"])
    out = tmp_path / "data"
    fetch_data.extract_flat(z, out)
    assert not (tmp_path / "evil.txt").exists()
    assert {p.name for p in out.iterdir()} == fetch_data.EXPECTED_FILES


def test_missing_file_is_an_error(tmp_path) -> None:
    z = tmp_path / "d.zip"
    make_zip(z, ["dishes.json"])
    with pytest.raises(RuntimeError, match="missing"):
        fetch_data.extract_flat(z, tmp_path / "data")


def test_identical_files_are_not_rewritten(tmp_path) -> None:
    z = tmp_path / "d.zip"
    make_zip(z, sorted(fetch_data.EXPECTED_FILES))
    out = tmp_path / "data"
    fetch_data.extract_flat(z, out)
    before = (out / "dishes.json").stat().st_mtime_ns
    fetch_data.extract_flat(z, out)
    assert (out / "dishes.json").stat().st_mtime_ns == before


def test_checksum_mismatch_exits_nonzero(tmp_path, monkeypatch) -> None:
    def fake_download(_url: str, dest: Path) -> None:
        dest.write_bytes(b"not the real archive")

    monkeypatch.setattr(fetch_data, "download", fake_download)
    monkeypatch.setattr(fetch_data, "DATA_DIR", tmp_path / "data")
    assert fetch_data.main() == 1
    assert not (tmp_path / "data").exists()  # nothing extracted after a bad checksum


def test_checksum_constant_looks_like_sha256() -> None:
    assert len(fetch_data.ZIP_SHA256) == 64
    assert hashlib.sha256(b"x").hexdigest() != fetch_data.ZIP_SHA256

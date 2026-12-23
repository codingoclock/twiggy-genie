"""Download the organisers' dataset into data/ and verify it before use.

Run once after cloning (and in CI before the tests):  uv run python scripts/fetch_data.py

WHY this exists: data/ is git-ignored (it is the organisers' dataset and it contains
deliberate prompt-injection text), so a fresh clone or a CI runner does not have it.
The exhaustive guardrail test needs all 3,000 dishes, so CI must fetch them.

WHY a checksum: we are about to feed a downloaded file into our database and tests. The
SHA-256 below was computed from a local copy and pins EXACTLY this archive; if the
file at the URL ever changes, or the download is corrupted, we stop instead of using it.

WHY it fails loudly: a silent skip would let CI go green without running the test that
checks every dish against every diet and allergen. Any problem raises and exits non-zero.

Only stdlib is used so this runs before (or without) `uv sync`.
"""

import hashlib
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ZIP_URL = "https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip"
ZIP_SHA256 = "c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"

# The archive holds one folder (twiggy_genie_v1/) with exactly these 6 files.
EXPECTED_FILES = {
    "README.md",
    "dishes.csv",
    "dishes.json",
    "intents.json",
    "restaurants.csv",
    "restaurants.json",
}

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def download(url: str, dest: Path) -> None:
    """Fetch the archive. Any network or HTTP error propagates (no silent fallback)."""
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (fixed https URL)
        dest.write_bytes(response.read())


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def extract_flat(zip_path: Path, target: Path) -> list[str]:
    """Write the 6 expected files into target/ (flattened). Returns the names written.

    WHY by file name and not zip paths: we never use a path from inside the archive to
    decide where to write ("zip slip"), so a hostile archive cannot escape data/.
    """
    target.mkdir(parents=True, exist_ok=True)
    found: dict[str, bytes] = {}
    with zipfile.ZipFile(zip_path) as archive:
        for member in archive.infolist():
            name = Path(member.filename).name
            if not member.is_dir() and name in EXPECTED_FILES:
                found[name] = archive.read(member)
    missing = EXPECTED_FILES - found.keys()
    if missing:
        raise RuntimeError(f"archive is missing expected files: {sorted(missing)}")
    for name, content in sorted(found.items()):
        out = target / name
        # Leave identical files untouched (we never want to modify data/ needlessly).
        if not out.exists() or out.read_bytes() != content:
            out.write_bytes(content)
    return sorted(found)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp) / "twiggy_genie_v1.zip"
        print("downloading dataset ...")
        download(ZIP_URL, zip_path)
        actual = sha256_of(zip_path)
        if actual != ZIP_SHA256:
            print(f"CHECKSUM MISMATCH: expected {ZIP_SHA256}, got {actual}", file=sys.stderr)
            return 1
        print("checksum ok")
        names = extract_flat(zip_path, DATA_DIR)
    print(f"wrote {len(names)} files to {DATA_DIR}: {', '.join(names)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

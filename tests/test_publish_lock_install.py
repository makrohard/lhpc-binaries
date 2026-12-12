"""publish.sh builds a venv next to the publish token to re-derive the provenance. It once ran `pip install --upgrade
pip` and `pip install <lhpc>` with open ranges, so any new PyPI release ran there. Every install line must now be
hash-locked (`--require-hashes`) or install the local tree alone (`--no-deps --no-build-isolation`)."""
import pathlib
import re

PUBLISH = pathlib.Path(__file__).resolve().parents[1] / "builders" / "publish.sh"


def test_publish_installs_only_hash_locked_packages():
    lines = [ln for ln in PUBLISH.read_text().splitlines() if re.search(r"\bpip\b.*\binstall\b", ln)]
    assert len(lines) == 2, lines   # the lock, then LHPC itself
    for ln in lines:
        assert "--upgrade" not in ln, ln
        assert "--require-hashes" in ln or ("--no-deps" in ln and "--no-build-isolation" in ln), ln
    assert "--require-hashes --no-deps -r" in lines[0] and "requirements.txt" in lines[0]
    assert "--only-binary=:all:" in lines[0], "an sdist in the lock would build with unhashed build deps"

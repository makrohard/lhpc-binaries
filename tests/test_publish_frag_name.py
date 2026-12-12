"""publish.sh reads four values from the build's fragment file. The fragment's NAME comes from the untrusted build
container, and the reads once pasted that path into Python source (`open('$FRAG')`): a quote in the name ran code
next to the publish token. The block now passes the path as an argument. This runs publish.sh's own block."""
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]
PUBLISH = ROOT / "builders" / "publish.sh"


def _block():
    """publish.sh from the STACK read through the runtime_deps read, as it runs."""
    m = re.search(r'^STACK="\$\(.*?^mapfile -t RTDEPS [^\n]*\n', PUBLISH.read_text(), re.S | re.M)
    assert m, "publish.sh's fragment reads moved"
    return m.group(0)


def test_a_quote_in_the_fragment_name_runs_nothing(tmp_path):
    mark = tmp_path / "MARK"
    frag = tmp_path / "x'+str(open(__import__('os').environ['MARK'],'w'))+'.frag.json"   # no '/' in a file name
    frag.write_text('{"stack": "demo", "filename": "demo-1.tar.zst", "sha256": "ab12", "runtime_deps": ["liba", "libb"]}')
    script = "set -e\n" + _block() + 'printf "%s\\n" "$STACK" "$FNAME" "$SHA" "${RTDEPS[@]}"\n'
    r = subprocess.run(["bash", "-c", script], cwd=ROOT, env={"PATH": "/usr/bin:/bin", "FRAG": str(frag), "MARK": str(mark)},
                       capture_output=True, text=True, timeout=60)
    assert not mark.exists(), "a quote in the fragment name ran code"
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines()[-5:] == ["demo", "demo-1.tar.zst", "ab12", "liba", "libb"]   # after the step banner

"""A download that breaks off is tried again: `builders/retry.sh`, its use in the clones and in the publish
step's read-back, the reads of release.py, and that no builder script downloads without it."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILDERS = ROOT / "builders"
sys.path.insert(0, str(BUILDERS))

import release  # noqa: E402


def _clean_env(tmp_path):
    """The whole environment of a command here, so no git setting of the host reaches it."""
    return {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}


def _run(tmp_path, script, stub="", fails=0):
    """`script` under bash, with a command `stub` that fails (status 7) its first `fails` calls,
    printing its arguments on the call that works. Returns (completed process, number of calls)."""
    bin_, count = tmp_path / "bin", tmp_path / "count"
    bin_.mkdir()
    if stub:
        (bin_ / stub).write_text(f'#!/bin/sh\necho x >> "{count}"\n'
                                 f'[ "$(wc -l < "{count}")" -gt {fails} ] || exit 7\necho "$*"\n')
        (bin_ / stub).chmod(0o755)
    r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + script], stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, timeout=30,
                       env=_clean_env(tmp_path) | {"PATH": f"{bin_}:{os.environ['PATH']}", "RETRY_DELAY": "0"})
    return r, len(count.read_text().splitlines()) if count.exists() else 0


@pytest.mark.parametrize("fails, calls, rc, out", [(0, 1, 0, "a b\n"), (2, 3, 0, "a b\n"), (3, 3, 7, "")])
def test_retry_stops_at_the_first_success_and_gives_up_after_the_third_try(tmp_path, fails, calls, rc, out):
    r, seen = _run(tmp_path, f'source "{BUILDERS}/retry.sh"\nretry 3 fetcher a b', "fetcher", fails)
    assert (r.returncode, r.stdout, seen) == (rc, out, calls), r.stderr


def test_a_pinned_clone_survives_one_failed_download(tmp_path):
    src, env = tmp_path / "src", _clean_env(tmp_path)
    git = ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(src)], check=True, env=env)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "one"], check=True, env=env)
    pin = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True,
                         env=env).stdout.strip()
    failed = tmp_path / "failed"      # git's first clone fails; everything else is the real git
    stub = f'git() {{ if [ "$1" = clone ] && [ ! -e "{failed}" ]; then touch "{failed}"; return 128; fi; command git "$@"; }}\n'
    r, _ = _run(tmp_path, f'{stub}source "{BUILDERS}/lib-build.sh"\nclone_pin "{src}" {pin} "{tmp_path}/dest"')
    assert r.returncode == 0 and failed.exists(), r.stderr
    assert (tmp_path / "dest" / ".git").is_dir()


@pytest.mark.parametrize("name", ["QSRC", "FNAME"])
def test_the_read_back_of_an_upload_survives_a_broken_off_download(tmp_path, name):
    lines = [ln for ln in (BUILDERS / "publish.sh").read_text().splitlines()
             if "gh release download" in ln and f'"${name}"' in ln]
    assert len(lines) == 1
    script = f'source "{BUILDERS}/retry.sh"\nPKG_REL=r QSRC=q FNAME=f VDIR=v\n{lines[0]}'
    r, seen = _run(tmp_path, script, "gh", fails=1)
    assert (r.returncode, seen) == (0, 2), r.stderr
    assert "--clobber" in r.stdout          # the second try may overwrite the first one's partial file


@pytest.fixture
def gh_calls(monkeypatch):
    """`gh_calls(*answers)`: what each call of gh prints, None for a call that fails; one call more is an error.
    Returns the subcommands and the waits seen."""
    def play(*answers):
        calls, slept = [], []

        def run(argv, **_kw):
            answer = answers[len(calls)]
            calls.append(argv[1:3])
            return subprocess.CompletedProcess(argv, int(answer is None), answer or b"", b"broke off")
        monkeypatch.setattr(release.subprocess, "run", run)
        monkeypatch.setattr("time.sleep", slept.append)
        return calls, slept
    return play


def test_the_list_of_files_is_read_again_after_a_failed_read(gh_calls):
    calls, slept = gh_calls(None, None, b'{"assets": [{"name": "index.json", "id": 7}]}')
    assert release.Release("o/r", "binaries").asset_names() == ["index.json"]
    assert len(calls) == 3 and slept == [5, 10]


def test_a_file_is_downloaded_again_after_a_failed_download(gh_calls):
    calls, slept = gh_calls(b'{"assets": [{"name": "index.json", "id": 7}]}', None, b"the index")
    assert release.Release("o/r", "binaries").read_asset("index.json") == b"the index"
    assert len(calls) == 3 and slept == [5]


def test_a_read_is_given_up_after_the_third_try(gh_calls):
    calls, _ = gh_calls(None, None, None)
    with pytest.raises(RuntimeError, match="broke off"):
        release.Release("o/r", "binaries").read_asset("index.json")
    assert len(calls) == 3


def test_an_upload_has_one_try(gh_calls, tmp_path):
    (tmp_path / "index.json").write_text("{}")
    calls, slept = gh_calls(b'{"assets": []}', None)
    with pytest.raises(RuntimeError, match="broke off"):
        release.Release("o/r", "binaries").upload(tmp_path / "index.json")
    assert [c[0] for c in calls] == ["api", "release"] and slept == []


@pytest.mark.parametrize("status, out", [(0, "v2.8.0\n"), (18, "")])      # 18: curl's transfer broke off
def test_the_newest_web_release_is_read_from_a_whole_answer(tmp_path, status, out):
    text = (BUILDERS / "meshtastic-web.sh").read_text()
    body = re.search(r"^latest_release\(\) \{.*?^\}$", text, re.M | re.S)
    assert body, "the web builder has no latest_release"
    curl = f"""curl() {{ while [ "$1" != -o ]; do shift; done; echo '{{"tag_name": "v2.8.0"}}' > "$2"; return {status}; }}\n"""
    # Called as the builder calls it: inside $( ), where bash does not stop at a failed command by itself.
    r, _ = _run(tmp_path, f'WORK="{tmp_path}"\n{curl}{body[0]}\nV="$(latest_release)"\necho "$V"')
    assert (r.returncode, r.stdout) == (status, out), r.stderr


DOWNLOAD = re.compile(r"\bgit\b[^|;&]*\b(clone|fetch|ls-remote)\b|\bcurl\b|\bwget\b|\bgh release download\b"
                      r"|\bdocker pull\b")
# Not a download that decides the run: a local page of the smoke, the offline probe, a best-effort fetch
# (the checkout after it decides), and names of packages. Not searched for: meson (qemu-source.sh says why it gets one
# try) and `pnpm install`, which repeats a failed fetch itself.
EXEMPT = re.compile(r"127\.0\.0\.1|--max-time 5 https://github\.com|\|\| true$|apt-get|ca-certificates curl|curl ca-certificates")


def _undeclared(text):
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    return [ln.strip() for ln in lines if DOWNLOAD.search(ln) and not re.search(r"(?<!-)\bretry 3 |--retry 3 --retry-all-errors", ln)
            and not EXEMPT.search(ln)]


def test_every_download_of_the_builder_is_tried_again():
    files = [*sorted(BUILDERS.glob("*.sh")), ROOT / ".github" / "workflows" / "build.yml"]
    found = {f.name: bad for f in files if (bad := _undeclared(f.read_text()))}
    assert found == {}
    # The search itself finds one:
    assert _undeclared("  git clone --quiet x y\n# git clone z") == ["git clone --quiet x y"]
    assert _undeclared("curl -f --retry 3 -o x y") != []      # curl alone does not repeat a cut transfer

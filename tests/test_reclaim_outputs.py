"""The build container writes out/ as root, and upload-artifact follows links: a link left in out/ would ship
whatever it points at. The Reclaim step drops every link and special file before the upload, always.
This runs the step's own `run:` text from build.yml with a pass-through sudo."""
import os
import pathlib
import re
import subprocess
import textwrap

ROOT = pathlib.Path(__file__).resolve().parents[1]
BUILD = ROOT / ".github" / "workflows" / "build.yml"


def _reclaim():
    """The Reclaim step's `if:` and `run:` text, and where it sits relative to the upload step."""
    wf = BUILD.read_text()
    m = re.search(r"\n( +)- name: Reclaim outputs[^\n]*\n((?:\1  [^\n]*\n)+)", wf)
    assert m, "build.yml's Reclaim step moved"
    body = m.group(2)
    block = re.search(r"\n( +)run: \|\n((?:\1  [^\n]*\n)+)", "\n" + body)
    line = re.search(r"\n +run: ([^|\n][^\n]*)\n", "\n" + body)
    assert block or line, "the Reclaim step has no `run:`"
    script = textwrap.dedent(block.group(2)) if block else line.group(1) + "\n"
    return body, script, m.start(), wf.index("- name: Hand off via artifact")


def test_links_and_fifos_never_reach_the_upload(tmp_path):
    body, script, at, upload = _reclaim()
    assert "if: always()" in body and at < upload, "Reclaim must always run, before the upload"
    assert re.search(r"^ +id: reclaim$", body, re.M), "the Reclaim step has no id"
    up = re.search(r"- name: Hand off via artifact\n +if: ([^\n]*)\n", BUILD.read_text())
    assert up and "steps.reclaim.outcome == 'success'" in up.group(1), "the upload must wait for a clean Reclaim"
    out = tmp_path / "out"
    (out / "sub").mkdir(parents=True)
    (out / "demo.tar.zst").write_bytes(b"x")
    (out / "sub" / "keep.txt").write_text("y")
    secret = tmp_path / "outside.txt"
    secret.write_text("not for upload")
    (out / "link").symlink_to(secret)
    (out / "sub" / "dirlink").symlink_to(tmp_path)
    os.mkfifo(out / "fifo")
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "sudo").write_text('#!/bin/sh\nexec "$@"\n')
    (stub / "sudo").chmod(0o755)
    r = subprocess.run(["bash", "-e", "-c", script], env={"PATH": f"{stub}:/usr/bin:/bin", "RUNNER_TEMP": str(tmp_path)},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    left = sorted(str(p.relative_to(out)) for p in out.rglob("*"))
    assert left == ["demo.tar.zst", "sub", "sub/keep.txt"]
    assert secret.read_text() == "not for upload"

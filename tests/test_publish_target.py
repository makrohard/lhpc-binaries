"""publish.sh's validation step binds the fragment's build target to the dispatched one (the fragment is untrusted
build output), and an entry for a PC target is published to index-v3.json only: index.json keeps the Pi's."""
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.requires_zstd

ROOT = Path(__file__).resolve().parents[1]
PUBLISH = ROOT / "builders" / "publish.sh"


def _validate(tmp_path, frag_target, frag_os, expected_target, index_name):
    """The validation heredoc of publish.sh, as it runs it, on one daemon artifact built for `frag_target`."""
    m = re.search(r'python3 - "\$FRAG" "\$OUT" <<\'PY\'\n(.*?)\nPY\n', PUBLISH.read_text(), re.S)
    assert m, "publish.sh's validation heredoc moved"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        ti = tarfile.TarInfo("src/loraham-daemon/loraham_daemon/run.sh")
        ti.size = 10
        tf.addfile(ti, io.BytesIO(b"#!/bin/sh\n"))
    (tmp_path / "a.tar").write_bytes(buf.getvalue())
    out = tmp_path / "out"
    out.mkdir()
    blob = subprocess.run(["zstd", "-q", "-1", "-c", str(tmp_path / "a.tar")], capture_output=True, check=True).stdout
    sha = hashlib.sha256(blob).hexdigest()
    (out / f"daemon-{sha}.tar.zst").write_bytes(blob)
    (out / "daemon.provenance.txt").write_text("x\n")
    comps = {"loraham-daemon": "b" * 40}
    frag = {"stack": "daemon", "filename": f"daemon-{sha}.tar.zst", "sha256": sha, "size": len(blob),
            "built_from": "f" * 40, "components": comps, "lhpc_commit": "c" * 40, "builder_commit": "d" * 40,
            "target": frag_target, "os": frag_os, "container_digest": "debian@sha256:" + "e" * 64,
            "runtime_deps": ["libgpiod2"], "smoke": {"mode": "mandatory", "result": "passed"},
            "extract_to": "runtime-root"}
    (out / "daemon.frag.json").write_text(json.dumps(frag))
    env = {"PATH": os.environ["PATH"], "BUILDERS_DIR": str(ROOT / "builders"), "EXPECTED_STACK": "daemon",
           "EXPECTED_BUILDER_COMMIT": "d" * 40, "EXPECTED_LHPC_COMMIT": "c" * 40,
           "EXPECTED_CONTAINER_DIGEST": "debian@sha256:" + "e" * 64, "EXPECTED_TARGET": expected_target,
           "EXPECTED_BUILT_FROM": "f" * 40, "EXPECTED_COMPONENTS": json.dumps(comps), "INDEX_NAME": index_name,
           "RECORDING": "[]"}
    return subprocess.run(["python3", "-", str(out / "daemon.frag.json"), str(out)], input=m.group(1), env=env,
                          cwd=tmp_path, capture_output=True, text=True, timeout=60)


def test_a_pc_build_validates_for_index_v3(tmp_path):
    r = _validate(tmp_path, "amd64-resolute", "resolute", "amd64-resolute", "index-v3.json")
    assert r.returncode == 0 and "VALIDATED daemon-" in r.stdout, r.stderr


def test_the_fragment_cannot_name_another_target(tmp_path):
    r = _validate(tmp_path, "amd64-trixie", "trixie", "aarch64-trixie", "index-v3.json")
    assert r.returncode != 0 and "fragment target='amd64-trixie' != trusted 'aarch64-trixie'" in r.stderr


def test_index_json_takes_no_pc_build(tmp_path):
    r = _validate(tmp_path, "amd64-trixie", "trixie", "amd64-trixie", "index.json")
    assert r.returncode != 0 and "unexpected target/os/extract_to" in r.stderr

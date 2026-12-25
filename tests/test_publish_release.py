"""publish.sh's own last part, from the release it uploads to until its end, against GitHub's releases kept as folders.

What runs before it (the controller's clone, the checks of the artifact) needs the network or has its own tests.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "builders"))
from lib_index import load_index_v3  # noqa: E402

pytestmark = pytest.mark.requires_zstd      # the MeshCom artifact is read with `tar --zstd`

PUBLISH = (ROOT / "builders" / "publish.sh").read_text()
RETRY = (ROOT / "builders" / "retry.sh").read_text() + "\n"      # publish.sh sources it in its first part
REPO = "makrohard/lhpc-binaries"
# $HUB/<release>/<file>; an empty file is what a broken upload leaves (state "starter"). BREAK names the upload that breaks.
FAKE_GH = '''#!/usr/bin/env python3
import json, os, pathlib, shutil, sys
a, hub = sys.argv[1:], pathlib.Path(os.environ["HUB"])
with open(os.environ["CALLS"], "a") as log:
    log.write(" ".join(os.path.basename(x) if x.startswith("/") else x for x in a if "\\n" not in x) + "\\n")
if a[0] == "release":
    rel = hub / a[2]
    if a[1] == "create":
        rel.mkdir()
    elif not rel.is_dir():
        sys.exit("release not found")
    elif a[1] == "view":
        done = 'select(.state == "uploaded")' in a[-1]
        print("\\n".join(sorted(p.name for p in rel.iterdir() if p.stat().st_size or not done)))
    elif a[1] == "upload":
        name = os.path.basename(a[3])
        if (rel / name).exists() and "--clobber" not in a:
            sys.exit("asset under the same name already exists: " + name)
        if name == os.environ.get("BREAK"):
            (rel / name).write_bytes(b"")
            sys.exit("HTTP 502")
        shutil.copy(a[3], rel / name)
    elif a[1] == "download" and (rel / a[4]).stat().st_size:
        shutil.copy(rel / a[4], a[6])
    else:
        sys.exit("fake gh: unexpected " + repr(a))
elif "/releases/tags/" in a[-1]:
    rel = hub / a[-1].rpartition("/")[2]
    print(json.dumps({"assets": [{"name": p.name, "id": rel.name + ":" + p.name} for p in rel.iterdir()]}))
else:
    path = next(x for x in a if "/releases/assets/" in x).rpartition("/")[2].split(":")
    file = hub.joinpath(*path)
    if "DELETE" in a:
        file.unlink()
    elif "PATCH" in a:
        file.rename(file.with_name(a[-1].removeprefix("name=")))
    else:
        sys.stdout.write(file.read_text())
'''


class World:
    """A runner's folder with one build of `stack`, and GitHub with `index-v3.json` in the release `binaries`."""

    def __init__(self, tmp, stack="meshcom", stacks=None):
        self.tmp, self.stack, self.hub, self.calls = tmp, stack, tmp / "hub", tmp / "calls"
        for d in ("bin", "out", "hub/binaries"):
            (tmp / d).mkdir(parents=True)
        (tmp / "bin" / "gh").write_text(FAKE_GH)
        (tmp / "bin" / "gh").chmod(0o755)
        (self.hub / "binaries" / "index-v3.json").write_text(json.dumps({"schema": 3, "stacks": stacks or {}}))
        source = b"the source of QEMU"
        self.source = f"meshcom-qemu-source-{hashlib.sha256(source).hexdigest()}.tar.zst"
        (tmp / "out" / self.source).write_bytes(source)
        note = tmp / "art/build/tool-cache/qemu-xtensa/v1/qemu/share/doc/qemu/SOURCE"
        note.parent.mkdir(parents=True)
        note.write_text(f"{self.source}\n")
        subprocess.run(["tar", "--zstd", "-cf", tmp / "art.tar.zst", "-C", tmp / "art", "."], check=True)
        blob = (tmp / "art.tar.zst").read_bytes()
        self.sha = hashlib.sha256(blob).hexdigest()
        self.package, self.provenance = f"{stack}-{self.sha}.tar.zst", f"{stack}-{self.sha}.provenance.txt"
        (tmp / "out" / self.package).write_bytes(blob)
        (tmp / "out" / self.provenance).write_text("where it comes from")
        web = {"channel": "dev", "web_version": "nightly-1"} if stack == "meshtastic-web" else {}
        components = {stack: "b" * 40, **({"meshtastic": "a" * 40} if web else {})}
        (tmp / "frag.json").write_text(json.dumps({
            "stack": stack, "filename": self.package, "sha256": self.sha, "size": len(blob), "built_from": "b" * 40,
            "components": components, "lhpc_commit": "c" * 40, "builder_commit": "d" * 40, "target": "aarch64-trixie",
            "os": "trixie", "container_digest": "x", "runtime_deps": [], "extract_to": "runtime-root",
            "smoke": {"mode": "mandatory", "result": "passed"}, **web}))
        (tmp / "dist-inputs.json").write_text("{}")

    def publish(self, breaks="", **names):
        """publish.sh with its own release names, or those in `names`; `breaks` = the upload that breaks off."""
        consts = dict(re.findall(r'^((?:PKG_)?REL)="([^"]*)"', PUBLISH, re.M), **names)
        head = "PROV_NAME=\"${STACK}-${SHA}.provenance.txt\"\ncp \"$OUT/${STACK}.provenance.txt\" \"$OUT/$PROV_NAME\"\n"
        assert PUBLISH.count(head) == 1
        env = {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "HUB": str(self.hub), "CALLS": str(self.calls),
               "BREAK": breaks, "BUILDERS_DIR": str(ROOT / "builders"), "REPO": REPO, "OUT": str(self.tmp / "out"),
               "FRAG": str(self.tmp / "frag.json"), "STACK": self.stack, "EXPECTED_STACK": self.stack,
               "FNAME": self.package, "SHA": self.sha, "PROV_NAME": self.provenance, "INDEX_NAME": "index-v3.json",
               "GITHUB_RUN_ID": "4242", "GITHUB_RUN_ATTEMPT": "1", "TMPDIR": str(self.tmp), **consts}
        self.calls.write_text("")
        return subprocess.run(["bash", "-euo", "pipefail", "-c", RETRY + PUBLISH.split(head)[1]], env=env, cwd=self.tmp,
                              capture_output=True, text=True, timeout=60)

    def files(self, release="binaries"):
        """{name: size} of a release, without the public index."""
        return {p.name: p.stat().st_size for p in (self.hub / release).iterdir() if p.name != "index-v3.json"}

    def entry(self, name="waiting-4242.json"):
        index, err = load_index_v3(json.loads((self.hub / "binaries" / name).read_text()))
        assert err == ""
        return index["stacks"][self.stack][0]


@pytest.mark.parametrize("broken", ["source", "package"])
def test_a_publish_whose_upload_broke_off_can_be_repeated(tmp_path, broken):
    """GitHub keeps the name of a broken upload. It is no published file: the repeat puts the whole one there."""
    w = World(tmp_path)
    out = w.publish(breaks=getattr(w, broken))
    assert out.returncode != 0 and w.files()[getattr(w, broken)] == 0
    assert "waiting-4242.json" not in w.files()
    out = w.publish()
    assert out.returncode == 0, out.stderr
    assert sorted(w.files()) == sorted([w.source, w.package, w.provenance, "waiting-4242.json"])
    assert all(w.files().values()) and w.entry()["sha256"] == w.sha


def test_a_package_and_its_source_are_uploaded_once(tmp_path):
    w = World(tmp_path)
    for uploads in ([w.source, w.package, w.provenance, "waiting-4242.json"], [w.provenance, "waiting-4242.json"]):
        out = w.publish()
        assert out.returncode == 0, out.stderr
        assert re.findall(r"^release upload binaries (\S+)", w.calls.read_text(), re.M) == uploads

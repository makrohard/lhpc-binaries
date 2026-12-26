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
# $HUB/<release>/<file>; an empty file is what a broken upload leaves (state "starter"). BREAK names the upload that breaks,
# HIDE the file no list shows.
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
            sys.exit("HTTP 422: already_exists " + name)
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
    print(json.dumps({"assets": [{"name": p.name, "id": rel.name + ":" + p.name, "state": "uploaded" if p.stat().st_size
                                  else "starter"} for p in rel.iterdir() if p.name != os.environ.get("HIDE")]}))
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

    def __init__(self, tmp, stack="meshcom", stacks=None, source=b"the source of QEMU"):
        self.tmp, self.stack, self.hub, self.calls = tmp, stack, tmp / "hub", tmp / "calls"
        for d in ("bin", "out", "hub/binaries"):
            (tmp / d).mkdir(parents=True)
        (tmp / "bin" / "gh").write_text(FAKE_GH)
        (tmp / "bin" / "gh").chmod(0o755)
        (self.hub / "binaries" / "index-v3.json").write_text(json.dumps({"schema": 3, "stacks": stacks or {}}))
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


def test_a_package_and_its_source_are_uploaded_once(tmp_path):
    w = World(tmp_path)
    for uploads in ([w.source, w.package, w.provenance, "waiting-4242.json"], [w.provenance]):
        out = w.publish()
        assert out.returncode == 0, out.stderr
        assert re.findall(r"^release upload \S+ (\S+)", w.calls.read_text(), re.M) == uploads


def test_a_waiting_build_is_never_replaced(tmp_path):
    """The test lab passes a build by its run id. The run's next attempt adds nothing to the same build, and another one
    is refused, by GitHub itself when the list of files does not show the first one."""
    w, other = World(tmp_path / "a"), World(tmp_path / "b", source=b"another build")
    assert w.publish().returncode == 0
    tested, other.hub = w.entry(), w.hub
    again = w.publish(GITHUB_RUN_ATTEMPT="2")
    assert again.returncode == 0 and "nothing to do" in again.stdout, again.stderr
    for hidden, said in ("", "another build"), ("waiting-4242.json", "already_exists waiting-4242.json"):
        out = other.publish(GITHUB_RUN_ATTEMPT="3", HIDE=hidden)
        assert out.returncode != 0 and said in out.stderr
    assert w.entry() == tested and tested["build_run"] == "4242.1"


def test_a_run_whose_waiting_file_broke_off_is_not_repeated(tmp_path):
    """Nothing is deleted under that name: a late list can show a complete file as one that broke off."""
    w = World(tmp_path)
    assert w.publish(breaks="waiting-4242.json").returncode != 0
    again = w.publish(GITHUB_RUN_ATTEMPT="2")
    assert again.returncode != 0 and "start a new build-binary run" in again.stderr
    assert w.files()["waiting-4242.json"] == 0 and "DELETE" not in w.calls.read_text()


BOTH = pytest.mark.parametrize("release", ["binaries", "binaries-2"])


@BOTH
@pytest.mark.parametrize("breaks", [None, "source", "package"], ids=["whole", "source broke", "package broke"])
def test_a_package_goes_to_the_package_release_and_its_entry_waits_in_the_rolling_one(tmp_path, release, breaks):
    """The first publish makes the release when it is missing. It may break off at any upload, and GitHub then keeps the
    name of the broken file: that is no published one, so the repeat puts the whole one there and ends the same."""
    w = World(tmp_path)
    if breaks:
        assert w.publish(PKG_REL=release, breaks=getattr(w, breaks)).returncode != 0
        assert w.files(release)[getattr(w, breaks)] == 0 and "waiting-4242.json" not in w.files()
    out = w.publish(PKG_REL=release)
    assert out.returncode == 0, out.stderr
    package = {w.source, w.package, w.provenance}
    assert set(w.files()) == {"waiting-4242.json"} | (package if release == "binaries" else set())
    assert set(w.files(release)) >= package and all(w.files(release).values())
    assert w.entry()["url"] == f"https://github.com/{REPO}/releases/download/{release}/{w.package}"


def test_the_new_release_gets_its_title_and_text(tmp_path):
    w = World(tmp_path)
    assert w.publish(PKG_REL="binaries-2").returncode == 0
    made = re.findall("^release create .*", w.calls.read_text(), re.M)
    assert len(made) == 1 and "--title lhpc packages (binaries-2) --notes Packages for LHPC" in made[0]
    assert w.publish(PKG_REL="binaries-2").returncode == 0
    assert "release create" not in w.calls.read_text()


@BOTH
def test_a_public_web_client_switches_the_index_where_it_is(tmp_path, release):
    """The way back too: an entry whose package is in the other release stays as it is, whatever PKG_REL says."""
    sha = "7" * 64
    old = {"filename": f"daemon-{sha}.tar.zst", "sha256": sha, "size": 1, "built_from": "x",
           "url": f"https://github.com/{REPO}/releases/download/binaries-2/daemon-{sha}.tar.zst",
           "components": {"daemon": "b" * 40}, "lhpc_commit": "c" * 40, "builder_commit": "d" * 40,
           "target": "aarch64-trixie", "os": "trixie", "container_digest": "x", "runtime_deps": [],
           "smoke": {"mode": "mandatory", "result": "passed"}, "extract_to": "runtime-root", "inputs": {},
           "published_at": "2026-12-01T00:00:00Z"}
    w = World(tmp_path, stack="meshtastic-web", stacks={"daemon": [old]})
    out = w.publish(PKG_REL=release)
    assert out.returncode == 0, out.stderr
    assert w.entry("index-v3.json")["url"].endswith(f"/{release}/{w.package}")
    assert json.loads((w.hub / "binaries" / "index-v3.json").read_text())["stacks"]["daemon"] == [old]
    assert set(w.files(release)) == {w.package, w.provenance}


def test_a_release_the_readers_do_not_know_is_refused_before_anything_is_uploaded(tmp_path):
    w = World(tmp_path)
    out = w.publish(PKG_REL="binaries-3")
    assert out.returncode == 4 and "not one of the package releases" in out.stderr
    assert w.calls.read_text() == "" and w.files() == {}


@pytest.mark.parametrize("files, said", [(899, False), (900, True)])
def test_a_release_that_fills_up_is_said_before_the_upload(tmp_path, files, said):
    """GitHub takes 1000 files. The publish goes on: the last hundred are the time to move to the next release."""
    w = World(tmp_path)
    (w.hub / "binaries-2").mkdir()
    for i in range(files):
        (w.hub / "binaries-2" / str(i)).write_text("x")
    out = w.publish(PKG_REL="binaries-2")
    assert out.returncode == 0, out.stderr
    assert ("::warning::release binaries-2 has 900 files" in out.stdout) is said and ("::warning" in out.stdout) is said

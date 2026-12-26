"""Moving waiting builds into index-v3.json (publish-waiting.yml): boxes install what that index lists, so each
refusal here must leave the release exactly as it was.

Run with: python3 -m pytest tests/
"""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "builders"))

import publish_waiting as pw  # noqa: E402
from lib_index import INDEX_V3_MAX_BYTES, validate_entry_v3  # noqa: E402
from release import Release  # noqa: E402

PI, PC = "aarch64-trixie", "amd64-trixie"
INDEX = "index-v3.json"


def _entry(sid, run, target=PI, pin="b", at="2026-12-01T00:00:00Z", release="o/r/releases/download/binaries"):
    """(entry, artifact bytes) of the build `run` made, a valid schema-3 entry; run None = one without `build_run`."""
    blob = f"{sid} {target} {run} {pin}".encode()
    sha = hashlib.sha256(blob).hexdigest()
    e = {"filename": f"{sid}-{sha}.tar.zst", "url": f"https://github.com/{release}/{sid}-{sha}.tar.zst", "sha256": sha,
         "size": len(blob), "built_from": pin * 40, "components": {sid: pin * 40}, "lhpc_commit": "c" * 40,
         "builder_commit": "d" * 40, "target": target, "os": "trixie", "container_digest": "x", "runtime_deps": [],
         "smoke": {"mode": "mandatory", "result": "passed"}, "extract_to": "runtime-root", "inputs": {},
         "published_at": at}
    if run is not None:
        e["build_run"] = f"{run}.1"
    assert validate_entry_v3(sid, e) == ""
    return e, blob


class FakeRelease(Release):
    """The rolling release: `public` {stack: [entry]}, one waiting file per (stack, entry, bytes) of `waiting`. A
    package goes to `binaries-2` when its entry says so; without one there is no such release."""

    def __init__(self, public, waiting):
        super().__init__("o/r", "binaries")
        self.assets, self.second = {INDEX: json.dumps({"schema": 3, "stacks": public}).encode()}, {}
        for sid, (entry, blob) in waiting:
            run = entry["build_run"].partition(".")[0]
            self.assets[f"waiting-{run}.json"] = json.dumps({"schema": 3, "stacks": {sid: [entry]}}).encode()
            (self.second if "/binaries-2/" in entry["url"] else self.assets)[entry["filename"]] = blob
        self.uploads, self.frozen, self.locked = [], False, False

    def asset_names(self):
        return sorted(self.assets)

    def read_asset(self, name, tag=""):
        files = self.second if tag == "binaries-2" else self.assets
        if tag == "binaries-2" and not files:
            raise RuntimeError(f"gh api releases/tags/{tag} failed: HTTP 404")
        if name not in files:
            raise FileNotFoundError(name)
        return files[name]

    def upload(self, path):
        self.uploads.append(path.name)
        if not self.frozen:
            self.assets[path.name] = path.read_bytes()

    def delete(self, name):
        if self.locked:
            raise RuntimeError("gh release delete-asset failed")
        del self.assets[name]

    def stacks(self):
        return json.loads(self.assets[INDEX])["stacks"]

    def waiting(self):
        return [n for n in self.asset_names() if n.startswith("waiting-")]


def _run(monkeypatch, release, ids):
    """publish_waiting.py's main() with the environment publish-waiting.yml sets."""
    monkeypatch.setattr(pw, "Release", lambda repo, tag: release)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("RUN_IDS", ids)
    return pw.main()


def _refused(monkeypatch, release, ids, why):
    before = dict(release.assets)
    with pytest.raises(SystemExit, match=why):
        _run(monkeypatch, release, ids)
    assert release.assets == before and release.uploads == []


def test_every_named_run_goes_public_in_one_upload():
    """A Pi and a PC build of one stack and another stack's build; the entries they join stay, also the public one that
    was published after these builds: it is older as a build, and a box takes the latest `published_at`."""
    old, _ = _entry("daemon", None, pin="a", at="2026-12-02T00:00:00Z")
    pi, pc, mesh = _entry("daemon", 11), _entry("daemon", 12, target=PC), _entry("meshtastic", 13)
    rel = FakeRelease({"daemon": [old]}, [("daemon", pi), ("daemon", pc), ("meshtastic", mesh)])
    now = "2026-12-30T10:00:00Z"
    pw.publish_waiting({13, 11, 12}, rel, now)
    assert rel.uploads == [INDEX] and rel.waiting() == []
    stacks = rel.stacks()
    assert [e["sha256"] for e in stacks["daemon"]] == [pc[0]["sha256"], pi[0]["sha256"], old["sha256"]]
    assert stacks["daemon"][2] == old
    assert max((e for e in stacks["daemon"] if e["target"] == PI), key=lambda e: e["published_at"])["build_run"] == "11.1"
    for (entry, _), moved in ((pc, stacks["daemon"][0]), (pi, stacks["daemon"][1]), (mesh, stacks["meshtastic"][0])):
        assert moved == dict(entry, published_at=now)


def test_of_two_builds_of_one_stack_the_later_run_is_the_newest():
    """Both get the same time, and a box takes the first of equal stamps."""
    first, second = _entry("daemon", 9, pin="a"), _entry("daemon", 10)
    rel = FakeRelease({}, [("daemon", first), ("daemon", second)])
    now = "2026-12-30T10:00:00Z"
    pw.publish_waiting({10, 9}, rel, now)
    assert [(e["build_run"], e["published_at"]) for e in rel.stacks()["daemon"]] == [("10.1", now), ("9.1", now)]


def test_a_repeat_is_done(monkeypatch, capsys):
    rel = FakeRelease({}, [("daemon", _entry("daemon", 11))])
    assert _run(monkeypatch, rel, "11") == 0
    moved = dict(rel.assets)
    assert _run(monkeypatch, rel, "11") == 0
    assert rel.assets == moved and rel.uploads == [INDEX]
    assert "run 11: public already" in capsys.readouterr().out


def test_a_file_that_cannot_be_deleted_does_not_fail_the_move(monkeypatch, capsys):
    """The build is public by then. The repeat deletes the file and leaves the entry as it is."""
    rel = FakeRelease({}, [("daemon", _entry("daemon", 11))])
    rel.locked = True
    assert _run(monkeypatch, rel, "11") == 0
    assert "waiting-11.json is left over" in capsys.readouterr().out
    public, rel.locked = rel.assets[INDEX], False
    assert _run(monkeypatch, rel, "11") == 0
    assert rel.waiting() == [] and rel.assets[INDEX] == public and rel.uploads == [INDEX]


def test_a_run_with_nothing_waiting_stops_the_whole_move(monkeypatch):
    rel = FakeRelease({}, [("daemon", _entry("daemon", 11))])
    _refused(monkeypatch, rel, "11 12", "run 12 has no waiting-12.json")


@pytest.mark.parametrize("artifact", ["gone", "changed"])
def test_an_artifact_that_is_not_the_entrys_is_refused(monkeypatch, artifact):
    entry, good = _entry("daemon", 11)
    rel = FakeRelease({}, [("daemon", (entry, good))])
    if artifact == "gone":
        del rel.assets[entry["filename"]]
    else:
        rel.assets[entry["filename"]] = good[::-1]      # the same size
    _refused(monkeypatch, rel, "11", "is missing" if artifact == "gone" else "does not match")


def test_one_move_takes_packages_from_both_releases(monkeypatch):
    first = _entry("daemon", 11)
    second = _entry("meshcom", 12, release="o/r/releases/download/binaries-2")
    rel = FakeRelease({}, [("daemon", first), ("meshcom", second)])
    assert _run(monkeypatch, rel, "11 12") == 0
    assert [rel.stacks()[s][0]["url"] for s in ("daemon", "meshcom")] == [first[0]["url"], second[0]["url"]]


@pytest.mark.parametrize("release", ["o/r/releases/download/binaries-3", "x/r/releases/download/binaries"])
def test_a_package_at_a_foreign_address_is_refused(monkeypatch, release):
    """Also when the file is in the rolling release: a box loads the `url`."""
    rel = FakeRelease({}, [("daemon", _entry("daemon", 11, release=release))])
    _refused(monkeypatch, rel, "11", "not in one of our releases")


def test_a_file_that_holds_another_runs_entry_is_refused(monkeypatch):
    rel = FakeRelease({}, [("daemon", _entry("daemon", 11))])
    rel.assets["waiting-12.json"] = rel.assets.pop("waiting-11.json")
    _refused(monkeypatch, rel, "12", "exactly one entry of run 12")


def test_an_older_build_is_not_put_before_a_later_public_one(monkeypatch):
    """Of the same stack and target only: the PC's later build does not hold back the Pi's."""
    later = _entry("daemon", 12, pin="a")[0]
    _refused(monkeypatch, FakeRelease({"daemon": [later]}, [("daemon", _entry("daemon", 11))]), "11", "a later build")
    rel = FakeRelease({"daemon": [dict(later, target=PC)]}, [("daemon", _entry("daemon", 11))])
    assert _run(monkeypatch, rel, "11") == 0


def test_an_index_past_what_a_controller_reads_is_refused(monkeypatch):
    public = [_entry("daemon", None, pin=p)[0] for p in "0123456789"]
    for e in public:
        e["container_digest"] = "x" * (INDEX_V3_MAX_BYTES // 10 - 900)
    rel = FakeRelease({"daemon": public}, [("daemon", _entry("daemon", 11))])
    _refused(monkeypatch, rel, "11", "a controller reads")


def test_an_upload_that_did_not_take_effect_is_not_confirmed(monkeypatch):
    rel = FakeRelease({}, [("daemon", _entry("daemon", 11))])
    rel.frozen = True
    with pytest.raises(SystemExit, match="NOT confirmed"):
        _run(monkeypatch, rel, "11")
    assert rel.waiting() == ["waiting-11.json"]


@pytest.mark.parametrize("ids", ["", " ", "11,12", "x", "0", "-1", "11.1", "../11"])
def test_malformed_run_ids_are_refused(monkeypatch, capsys, ids):
    rel = FakeRelease({}, [])
    assert _run(monkeypatch, rel, ids) == 2
    assert "RUN_IDS" in capsys.readouterr().err and rel.uploads == []


def test_the_workflow_passes_the_run_ids_and_shares_the_publishers_group():
    text = (ROOT / ".github" / "workflows" / "publish-waiting.yml").read_text()
    assert "RUN_IDS: ${{ github.event.inputs.runs }}" in text and "run: python3 builders/publish_waiting.py" in text
    assert re.search(r"^concurrency:\n  group: publish\b.*\n  cancel-in-progress: false$", text, re.M)


def test_every_job_of_the_publish_group_waits_its_turn():
    """Three targets of one package can end together. Without `queue: max` GitHub keeps one waiting job per group
    and cancels it when the next one comes, and a single member without it cancels the others' waiting jobs."""
    settings = {}
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for indent, rest in re.findall(r"^( *)group: publish\b.*\n((?:\1\S.*\n)*)", path.read_text(), re.M):
            settings[path.name] = re.findall(r"^ *([\w-]+): (\S+)", rest, re.M)
    want = [("cancel-in-progress", "false"), ("queue", "max")]
    assert settings == {name: want for name in ("build.yml", "publish-waiting.yml", "rollback.yml")}

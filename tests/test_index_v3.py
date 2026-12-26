"""The second index (schema 3, `index-v3.json`): a per-stack history with one entry per distinct
composition, never cut by a count.

Run with: python3 -m pytest tests/
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "builders"))

from lib_index import (INDEX_V3_MAX_BYTES, index_name, inputs_map, load_index_v3,  # noqa: E402
                       merge_v3, v3_size_error, validate_entry_v3)

REPO = "o/r"
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "entry_key_vectors.json")) as _fh:
    WEB = next(v["entry"] for v in json.load(_fh)["vectors"] if v["stack"] == "meshtastic-web")


def _entry(n, pin="b" * 40, inputs=None, sid="meshtastic"):
    """A valid schema-3 entry; `n` makes the artifact (and so its filename) distinct."""
    sha = f"{n:064x}"
    e = {"filename": f"{sid}-{sha}.tar.zst",
         "url": f"https://github.com/{REPO}/releases/download/binaries/{sid}-{sha}.tar.zst",
         "sha256": sha, "size": 10, "built_from": pin, "components": {"meshtastic": pin},
         "lhpc_commit": "c" * 40, "builder_commit": "d" * 40, "target": "aarch64-trixie",
         "os": "trixie", "container_digest": "debian@sha256:" + "e" * 64,
         "runtime_deps": ["libgpiod2"], "smoke": {"mode": "mandatory", "result": "passed"},
         "extract_to": "runtime-root",
         "inputs": {"meshtastic": "f" * 64} if inputs is None else inputs,
         "published_at": "2026-10-16T08:00:00Z"}
    assert validate_entry_v3(sid, e) == "", validate_entry_v3(sid, e)
    return e


def _publish(idx, e, sid="meshtastic"):
    """One publication as publish.sh does it: merge, write, read back through the validator."""
    merged = json.loads(json.dumps(merge_v3(idx, sid, e)))
    idx, err = load_index_v3(merged)
    assert err == "", err
    return idx


def test_an_old_composition_stays_after_25_newer_publications_of_other_compositions():
    idx = _publish({"schema": 3, "stacks": {}}, _entry(0, pin="0" * 40))
    for n in range(1, 26):
        idx = _publish(idx, _entry(n, pin=f"{n:040x}"))
    hist = idx["stacks"]["meshtastic"]
    assert len(hist) == 26
    assert hist[-1] == _entry(0, pin="0" * 40)            # the oldest, unchanged, still listed
    assert [e["components"]["meshtastic"] for e in hist] == [f"{n:040x}" for n in range(25, -1, -1)]


def test_a_rebuild_of_the_same_composition_replaces_it_and_moves_to_the_front():
    idx = _publish({"schema": 3, "stacks": {}}, _entry(1, pin="1" * 40))
    idx = _publish(idx, _entry(2, pin="2" * 40))
    idx = _publish(idx, _entry(3, pin="1" * 40))           # same composition, new artifact
    assert [e["sha256"] for e in idx["stacks"]["meshtastic"]] == [f"{3:064x}", f"{2:064x}"]


def test_other_inputs_are_another_composition():
    idx = _publish({"schema": 3, "stacks": {}}, _entry(1))
    idx = _publish(idx, _entry(2, inputs={"meshtastic": "a" * 64}))
    assert len(idx["stacks"]["meshtastic"]) == 2


def test_other_stacks_are_untouched():
    idx = _publish({"schema": 3, "stacks": {}}, _entry(1, sid="daemon", inputs={}), sid="daemon")
    idx = _publish(idx, _entry(2))
    assert [e["sha256"] for e in idx["stacks"]["daemon"]] == [f"{1:064x}"]


def test_entry_rejections():
    for over, msg in [
            ({"inputs": {"other": "f" * 64}}, "bad inputs entry"),
            ({"inputs": {"meshtastic": "short"}}, "bad inputs entry"),
            ({"published_at": "2026-10-16 08:00:00"}, "published_at"),
            ({"channel": "stable"}, "unexpected field"),       # B2 adds it, B1 refuses it
            ({"smoke": {"mode": "skipped", "result": "skipped"}}, "smoke gate")]:
        e = dict(_entry(1), **over)
        assert msg in validate_entry_v3("meshtastic", e), over
    for field in ("inputs", "published_at"):
        e = _entry(1)
        del e[field]
        assert "missing" in validate_entry_v3("meshtastic", e), field


def test_published_at_is_ascii_digits_only():
    # The controller's reader takes [0-9] only; `\d` would also take Arabic-Indic digits.
    import time
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())     # what publish.sh writes
    assert validate_entry_v3("meshtastic", dict(_entry(1), published_at=stamp)) == ""
    e = dict(_entry(1), published_at="\u0662\u0660\u0662\u0666-10-16T08:00:00Z")
    assert "published_at" in validate_entry_v3("meshtastic", e)


def test_a_numeric_digest_or_pin_is_refused():
    # 10**63 prints as 64 decimal digits, which a check on str(digest) would take for hex.
    e = dict(_entry(1), inputs={"meshtastic": 10**63})
    assert "bad inputs entry" in validate_entry_v3("meshtastic", e)
    raw = {"schema": 3, "stacks": {"meshtastic": [json.loads(json.dumps(e))]}}
    assert "bad inputs entry" in load_index_v3(raw)[1]
    e = dict(_entry(1), components={"meshtastic": 10**39}, inputs={})
    assert "bad components entry" in validate_entry_v3("meshtastic", e)


def test_load_refusals():
    good = {"schema": 3, "stacks": {"meshtastic": [_entry(1)]}}
    assert load_index_v3(good)[1] == ""
    bad_entry = dict(_entry(1), size=0)
    for doc in ({"schema": 2, "stacks": {}},
                {"schema": 3, "stacks": {}, "extra": 1},
                {"schema": 3, "stacks": {"meshtastic": _entry(1)}},
                {"schema": 3, "stacks": {"meshtastic": [bad_entry]}},
                {"schema": 3},
                [1]):
        idx, err = load_index_v3(doc)
        assert idx is None and err, doc


def test_inputs_map():
    assert inputs_map([], []) == ({}, "")
    assert inputs_map(["meshtastic"], ["f" * 64]) == ({"meshtastic": "f" * 64}, "")
    assert "more than one component" in inputs_map(["a", "b"], ["f" * 64, "e" * 64])[1]
    assert "0 .lhpc-build-inputs member(s)" in inputs_map(["meshtastic"], [])[1]
    assert "2 .lhpc-build-inputs member(s)" in inputs_map(["meshtastic"], ["f" * 64] * 2)[1]


def test_index_name():
    base = f"https://github.com/{REPO}/releases/download/binaries/"
    assert index_name(base + "index.json", REPO, "binaries") == "index.json"
    assert index_name(base + "index-v3.json", REPO, "binaries") == "index-v3.json"
    for url in (base + "index.prev.json", base + "SHA256SUMS",
                "https://github.com/x/y/releases/download/binaries/index-v3.json",
                base.replace("https", "http") + "index-v3.json"):
        assert index_name(url, REPO, "binaries") is None, url


def test_another_target_is_another_composition():
    # Only aarch64-trixie validates today, so this merges directly: the key must still tell two
    # targets apart, or a second target's build would replace the first's.
    a, b = _entry(1), dict(_entry(2), target="x86_64-trixie")
    idx = merge_v3(merge_v3({"schema": 3, "stacks": {}}, "meshtastic", a), "meshtastic", b)
    assert [e["target"] for e in idx["stacks"]["meshtastic"]] == ["x86_64-trixie", "aarch64-trixie"]
    idx = merge_v3(idx, "meshtastic", _entry(3))                 # a same-target rebuild
    assert [e["sha256"][-1] for e in idx["stacks"]["meshtastic"]] == ["3", "2"]


def test_a_history_past_what_a_controller_reads_is_refused():
    assert v3_size_error("x" * INDEX_V3_MAX_BYTES) == ""
    assert "past the" in v3_size_error("x" * (INDEX_V3_MAX_BYTES + 1))


def test_inputs_come_only_from_the_components_the_artifact_covers():
    # The meshtastic stack also holds the web client (`meshtastic-web`, its own index entries), which
    # records asset inputs too; it is not in the artifact, so it is not a key of the entry's inputs.
    from types import SimpleNamespace as NS

    from lib_provenance import recording_components
    comps = [NS(id="meshtastic", build_inputs=(("cli", "2.7"),), asset_inputs=()),
             NS(id="meshtastic-web", build_inputs=(), asset_inputs=("meshtastic-web-assets.sh",)),
             NS(id="meshtastic-cli-venv", build_inputs=(), asset_inputs=())]
    st = NS(components=comps, binary=NS(covers=("meshtastic",)))
    assert recording_components(st) == ["meshtastic"]
    assert inputs_map(recording_components(st), ["f" * 64])[1] == ""


# ---- publish.sh's last part: the index it reads, and the one file it writes ----

PUBLISH_SH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "builders", "publish.sh")
FAKE_GH = """#!/usr/bin/env python3
import os, pathlib, shutil, sys
a = sys.argv[1:]
new, live = pathlib.Path(os.environ["FAKE_RELEASED"]), pathlib.Path(os.environ["FAKE_INDEX"])
files = {5: os.environ["INDEX_NAME"], **{100 + i: p.name for i, p in enumerate(sorted(new.iterdir()))}}
if not live.exists():
    del files[5]
if a[:2] == ["release", "view"]:
    print(os.environ["FAKE_ASSETS"])
elif a[0] == "api" and a[1].endswith("/releases/tags/binaries"):
    print('{"assets": [%s]}' % ", ".join('{"name": "%s", "id": %d}' % (n, i) for i, n in files.items()))
elif a[:3] == ["api", "-X", "DELETE"]:
    (live if a[3].endswith("/releases/assets/5") else new / files[int(a[3].rpartition("/")[2])]).unlink()
elif a[:3] == ["api", "-X", "PATCH"] and a[5].removeprefix("name=") not in files.values():
    (new / files[int(a[3].rpartition("/")[2])]).rename(new / a[5].removeprefix("name="))
elif a[0] == "api" and a[-1].endswith("/releases/assets/5"):
    sys.stdout.write(live.read_text())
elif a[0] == "api" and "/releases/assets/" in a[-1]:
    sys.stdout.write((new / files[int(a[-1].rpartition("/")[2])]).read_text())
elif a[:3] == ["release", "upload", "binaries"]:
    shutil.copy(a[3], new)
else:
    sys.exit("fake gh: unexpected " + repr(a))
"""


def _merge_step(tmp_path, assets, live, frag_extra=None, run=("4242", "3"), stack="meshcom", index="index-v3.json",
                waiting=None):
    """publish.sh's own last part (all after the asset upload), run against a fake `gh` that lists `assets`, serves
    `live` as `index` and copies an upload to `released/`, where the run's file `waiting` is already. The script before
    it clones the controller, so only this part is run offline; its text is read from publish.sh itself."""
    import subprocess
    text = open(PUBLISH_SH).read()
    head = 'echo "uploaded asset verified"\n'
    assert text.count(head) == 1
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "gh").write_text(FAKE_GH)
    (tmp_path / "bin" / "gh").chmod(0o755)
    (tmp_path / "live.json").write_text(json.dumps(live))
    (tmp_path / "released").mkdir()
    if waiting is not None:
        (tmp_path / "released" / f"waiting-{run[0]}.json").write_text(json.dumps(waiting))
    entry = WEB if stack == "meshtastic-web" else _entry(7, sid=stack)
    frag = {k: v for k, v in entry.items() if k not in ("inputs", "published_at", "build_run")}
    (tmp_path / "frag.json").write_text(json.dumps(dict(frag, stack=stack, **(frag_extra or {}))))
    (tmp_path / "dist-inputs.json").write_text(json.dumps(entry["inputs"]))
    env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "EXPECTED_STACK": stack, "STACK": stack,
           "INDEX_NAME": index, "FAKE_ASSETS": "\n".join(assets), "FNAME": entry["filename"],
           "REPO": REPO, "REL": "binaries", "PKG_REL": "binaries", "FRAG": str(tmp_path / "frag.json"),
           "FAKE_INDEX": str(tmp_path / "live.json"), "FAKE_RELEASED": str(tmp_path / "released"),
           "BUILDERS_DIR": os.path.join(os.path.dirname(PUBLISH_SH))}
    if run is not None:      # a runner always sets both; None = a publish outside Actions
        env.update(GITHUB_RUN_ID=run[0], GITHUB_RUN_ATTEMPT=run[1])
    return subprocess.run(["bash", "-euo", "pipefail", "-c", text.split(head)[1]], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=30)


def _released(tmp_path):
    """The files the publish uploaded: {name: content}."""
    return {p.name: json.loads(p.read_text()) for p in (tmp_path / "released").iterdir() if p.suffix == ".json"}


def test_a_release_without_its_history_fails_the_publish_instead_of_starting_an_empty_one(
        tmp_path):
    """A failed `--clobber` (or a deleted asset) followed by the next publish read as empty and
    replaced every stack's history with one entry. The first index of a release is made by hand."""
    out = _merge_step(tmp_path, ["meshcom-x.tar.zst", "index.json"], {})
    assert out.returncode != 0 and "has no index-v3.json" in out.stderr
    assert _released(tmp_path) == {}


def test_an_index_json_left_beside_its_name_is_not_replaced_by_an_empty_one(tmp_path):
    """A release without index.json starts one, but not while the complete one is there as `new-index.json`."""
    out = _merge_step(tmp_path, ["index-v3.json", "new-index.json"], {}, index="index.json")
    assert out.returncode != 0 and "new-index.json" in out.stderr
    assert _released(tmp_path) == {}


def test_a_program_build_waits_and_leaves_the_public_index_alone(tmp_path):
    """Boxes install what index-v3.json lists; a build no test lab has seen only goes into its run's own file."""
    live = _publish({"schema": 3, "stacks": {}}, _entry(1))
    out = _merge_step(tmp_path, ["index.json", "index-v3.json"], live)
    assert out.returncode == 0, out.stderr
    released = _released(tmp_path)
    assert list(released) == ["waiting-4242.json"]
    waiting, err = load_index_v3(released["waiting-4242.json"])
    assert err == "" and [(s, [e["sha256"] for e in es]) for s, es in waiting["stacks"].items()] \
        == [("meshcom", [f"{7:064x}"])]


@pytest.mark.parametrize("public", [False, True], ids=["waits", "public"])
@pytest.mark.parametrize("build, run, refused", [(8, "4242", True), (7, "4242", False), (8, "4243", False)],
                         ids=["another-build", "same-build", "another-run"])
def test_a_run_that_is_run_again_keeps_the_build_it_made(tmp_path, public, build, run, refused):
    """The test lab and publish-waiting know a build by its run id: no untested one gets the id of a tested one."""
    first = _publish({"schema": 3, "stacks": {}}, dict(_entry(build, sid="meshcom"), build_run=f"{run}.1"), "meshcom")
    out = _merge_step(tmp_path, ["index-v3.json"], first if public else {"schema": 3, "stacks": {}}, run=("4242", "2"),
                      waiting=first if not public and run == "4242" else None)
    after = _released(tmp_path).get("waiting-4242.json")
    if refused:
        assert out.returncode != 0 and "another build" in out.stderr
        assert after == (None if public else first)
    else:
        assert out.returncode == 0, out.stderr
        if public and run == "4242":
            assert after is None, "a repeat of publish-waiting would move it as a new build"
        else:
            assert [(e["build_run"], e["sha256"]) for e in after["stacks"]["meshcom"]] == [("4242.2", f"{7:064x}")]


def test_a_web_client_goes_public_and_keeps_every_other_stack(tmp_path):
    """The web client's whole check is in its own build, so nothing waits for it."""
    live = _publish({"schema": 3, "stacks": {}}, _entry(1))
    out = _merge_step(tmp_path, ["index.json", "index-v3.json"], live, stack="meshtastic-web")
    assert out.returncode == 0, out.stderr
    released = _released(tmp_path)
    assert list(released) == ["index-v3.json"] and not (tmp_path / "live.json").exists()
    stacks = released["index-v3.json"]["stacks"]
    assert stacks["meshtastic"] == live["stacks"]["meshtastic"]
    assert [e["sha256"] for e in stacks["meshtastic-web"]] == [WEB["sha256"]]


def test_a_publish_for_an_older_controller_still_switches_index_json(tmp_path):
    """Only index-v3 has a waiting file: a manifest that names index.json is published as before."""
    out = _merge_step(tmp_path, ["index.json"], {"schema": 2, "stacks": {}}, index="index.json")
    assert out.returncode == 0, out.stderr
    released = _released(tmp_path)
    assert sorted(released) == ["index.json", "index.prev.json"]
    assert released["index.json"]["stacks"]["meshcom"]["sha256"] == f"{7:064x}"


# ---- build_run: which workflow run (id + attempt) published an entry ----

def test_the_published_entry_names_its_run_and_attempt(tmp_path):
    """A release bot tells its own entry from another run's identical build by this field; a re-run
    of one workflow run is another attempt, so the attempt is part of it."""
    live = _publish({"schema": 3, "stacks": {}}, _entry(1))
    out = _merge_step(tmp_path, ["index.json", "index-v3.json"], live, run=("4242", "3"))
    assert out.returncode == 0, out.stderr
    assert _released(tmp_path)["waiting-4242.json"]["stacks"]["meshcom"][0]["build_run"] == "4242.3"


def test_the_fragment_cannot_name_its_own_run(tmp_path):
    """The fragment comes from the build job (untrusted); the run comes from the publisher's runner."""
    live = _publish({"schema": 3, "stacks": {}}, _entry(1))
    out = _merge_step(tmp_path, ["index.json", "index-v3.json"], live,
                      frag_extra={"build_run": "1.1"}, run=("4242", "3"))
    assert out.returncode == 0, out.stderr
    assert _released(tmp_path)["waiting-4242.json"]["stacks"]["meshcom"][0]["build_run"] == "4242.3"


def test_a_publish_without_its_run_fails(tmp_path):
    live = _publish({"schema": 3, "stacks": {}}, _entry(1))
    out = _merge_step(tmp_path, ["index.json", "index-v3.json"], live, run=None)
    assert out.returncode != 0 and "GITHUB_RUN_ID" in out.stderr
    assert _released(tmp_path) == {}


def test_a_publish_without_its_run_stops_before_anything_is_fetched_or_uploaded(tmp_path):
    """publish.sh from its first line: without the runner's run id and attempt it stops before the
    first network or release call (the provenance asset is uploaded with --clobber long before
    the index is merged)."""
    import subprocess
    (tmp_path / "bin").mkdir()
    for tool in ("gh", "git", "curl"):
        (tmp_path / "bin" / tool).write_text(
            f'#!/bin/sh\necho "{tool} $*" >> "{tmp_path}/calls"\nexit 1\n')
        (tmp_path / "bin" / tool).chmod(0o755)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "meshcom.frag.json").write_text("{}")
    env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "GITHUB_REPOSITORY": REPO,
           "EXPECTED_STACK": "meshcom", "EXPECTED_BUILDER_COMMIT": "d" * 40,
           "EXPECTED_LHPC_COMMIT": "c" * 40, "EXPECTED_CONTAINER_DIGEST": "x",
           "HOME": str(tmp_path)}
    for missing in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"):
        given = {k: v for k, v in {"GITHUB_RUN_ID": "4242", "GITHUB_RUN_ATTEMPT": "3"}.items()
                 if k != missing}
        out = subprocess.run(["bash", PUBLISH_SH, str(tmp_path / "out")], env=dict(env, **given),
                             cwd=tmp_path, capture_output=True, text=True, timeout=30)
        assert out.returncode != 0 and missing in out.stderr, out.stderr
        assert not (tmp_path / "calls").exists(), (tmp_path / "calls").read_text()


def test_a_pc_target_lives_in_index_v3_with_its_own_os():
    for target, os_, ok in (("amd64-trixie", "trixie", True), ("amd64-resolute", "resolute", True),
                            ("amd64-resolute", "trixie", False), ("x86_64-trixie", "trixie", False)):
        e = dict(_entry(1, sid="meshcom"), target=target, os=os_)
        assert (validate_entry_v3("meshcom", e) == "") is ok, (target, os_)


def test_build_run_is_optional_and_checked_when_present():
    legacy = _entry(1)
    assert "build_run" not in legacy and validate_entry_v3("meshtastic", legacy) == ""
    assert validate_entry_v3("meshtastic", dict(_entry(1), build_run="43617170998.2")) == ""
    for bad in (4242, "4242", "4242.", ".3", "4242.3.1", "a.3", "4242.3\n", "\u0664.3", ""):
        assert "build_run" in validate_entry_v3("meshtastic", dict(_entry(1), build_run=bad)), bad
    # a legacy history still loads, beside a new entry
    idx = _publish({"schema": 3, "stacks": {}}, _entry(1))
    _publish(idx, dict(_entry(2), build_run="7.1"))

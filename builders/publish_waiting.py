#!/usr/bin/env python3
"""Make waiting builds public: move their entries from `waiting-<run id>.json` into index-v3.json.

publish.sh uploads a build and leaves its entry in that file, which no controller reads. Once the test lab has
passed the build, this puts the entries of every named run into index-v3.json in ONE upload, with `published_at` =
now (a controller installs the entry with the latest one), reads the index back and deletes the files.

Nothing is changed unless every named run can be moved. A run whose entry is public already is done, so a repeat
leaves the index as it is. A file that cannot be deleted afterwards is only reported: no controller reads it, and a
repeat deletes it. It refuses when a later run's build of the same stack and target is public: the older build would
become the newest. It never executes anything from an artifact and runs under the publisher's `publish` concurrency
group.

Env: RUN_IDS (the build-binary run ids, separated by blanks), GITHUB_REPOSITORY, RELEASE_TAG (default "binaries")
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.environ.get("BUILDERS_DIR", "builders"))
from lib_index import merge_v3, v3_size_error  # noqa: E402
from release import Release  # noqa: E402
from rollback import INDEX_V3, validated_v3  # noqa: E402


def run_of(entry: dict) -> int:
    """The workflow run that built an entry (`build_run` is <run id>.<run attempt>); 0 for one without it."""
    return int(entry.get("build_run", "0").partition(".")[0])


def _waiting_entry(run: int, release: Release) -> tuple:
    """(stack, entry) of the run's waiting file, its artifact present and unchanged; else SystemExit."""
    name = f"waiting-{run}.json"
    stacks = validated_v3(release.read_asset(name), name)["stacks"]
    found = [(sid, e) for sid, entries in stacks.items() for e in entries]
    if len(found) != 1 or run_of(found[0][1]) != run:
        raise SystemExit(f"FAIL: {name} does not hold exactly one entry of run {run}")
    entry = found[0][1]
    try:
        blob = release.read_package(entry)
    except FileNotFoundError:
        raise SystemExit(f"FAIL: {name}: {entry['url']} is missing, or not in one of our releases") from None
    if hashlib.sha256(blob).hexdigest() != entry["sha256"] or len(blob) != entry["size"]:
        raise SystemExit(f"FAIL: {name}: {entry['filename']} does not match its entry")
    return found[0]


def publish_waiting(runs: set, release: Release, now: str) -> list:
    """Move the runs' entries into index-v3.json. Returns the report lines; SystemExit on any refusal."""
    live = validated_v3(release.read_asset(INDEX_V3), "the live index-v3")
    names = release.asset_names()
    report, moved = [], False
    for run in sorted(runs):            # ascending: of two builds of one stack the later run ends up first
        if f"waiting-{run}.json" not in names:
            if any(run_of(e) == run for entries in live["stacks"].values() for e in entries):
                report.append(f"run {run}: public already")
                continue
            raise SystemExit(f"FAIL: run {run} has no waiting-{run}.json and no public entry -- nothing was changed")
        sid, entry = _waiting_entry(run, release)
        if any(e.get("build_run") == entry["build_run"] for e in live["stacks"].get(sid, [])):
            report.append(f"run {run}: public already")
            continue
        if any(e["target"] == entry["target"] and run_of(e) > run for e in live["stacks"].get(sid, [])):
            raise SystemExit(f"FAIL: run {run}: a later build of {sid} for {entry['target']} is public -- refusing "
                             "to put an older one before it; nothing was changed")
        entry["published_at"] = now
        merge_v3(live, sid, entry)
        moved = True
        report.append(f"run {run}: {sid} for {entry['target']} -> {entry['filename']}")
    if moved:
        text = json.dumps(live, indent=2, sort_keys=True)     # as publish.sh writes it
        validated_v3(text.encode(), "the index-v3 after the move")
        err = v3_size_error(text)
        if err:
            raise SystemExit(f"FAIL: {err} -- refusing to publish; nothing was changed")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / INDEX_V3
            out.write_text(text)
            release.upload(out)
        if validated_v3(release.read_asset(INDEX_V3), "the index-v3 read back after the move") != live:
            raise SystemExit("FAIL: the index-v3 read back is not what was written -- the move is NOT confirmed")
        report.append("index-v3 read back and confirmed")
    for run in sorted(runs):
        if f"waiting-{run}.json" in names:
            try:
                release.delete(f"waiting-{run}.json")
            except RuntimeError as exc:
                report.append(f"waiting-{run}.json is left over: {exc}")
    return report


def main() -> int:
    ids = os.environ.get("RUN_IDS", "").split()
    if not ids or not all(re.fullmatch(r"[1-9][0-9]*", i) for i in ids):
        print("FAIL: RUN_IDS must be build-binary run ids separated by blanks", file=sys.stderr)
        return 2
    release = Release(os.environ["GITHUB_REPOSITORY"], os.environ.get("RELEASE_TAG", "binaries"))
    for line in publish_waiting({int(i) for i in ids}, release, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())):
        print(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

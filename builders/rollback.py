#!/usr/bin/env python3
"""Point one or more stacks back at a previously published artifact — no rebuild.

The publisher keeps every artifact it published (content-addressed, never clobbered) and the index
it replaced, so rolling back is a POINTER move: re-file an entry that was already built,
smoke-tested, runtime-tested and validated.

What this refuses to do, and why:

  * it never rolls back a stack whose LIVE entry is not the one the caller says it published.
    An automated release records the entry its own build produced; if the live entry is
    something else, someone published in between and this would silently delete their work.
    That is a reported CONFLICT, not a rollback.
  * it never restores an entry it cannot re-validate with the SAME rules a publish passes
    (`lib_index.validate_entry`), and never one whose artifact is missing or whose bytes do
    not hash to the recorded sha256.
  * it never executes anything from an artifact. It reads names, bytes and hashes.

It runs under the publisher's own `publish` concurrency group, so it cannot interleave with a
publish of the same repository.

Mode `withdraw-v3` removes entries from `index-v3.json` instead (`withdraw_v3`): the release
bot's own unproven builds, each named by its exact `entry_key`. It refuses when an entry of the
same file and sha256 is live with other provenance (another publisher), so it never removes
somebody else's entry.

Env:
  MODE           `restore` (default; index.json, as below) or `withdraw-v3`
  KEYS_JSON      withdraw-v3: {stack: [[filename, sha256, fp, comp], ...]}; its stacks = STACKS
  STACKS         comma-separated stack ids to restore (required)
  SNAPSHOT_JSON  the index to restore FROM (optional; default: the published index.prev.json)
  EXPECT_JSON    {stack: entry} the caller published and expects to find live (optional but
                 strongly advised: without it a foreign entry cannot be told from your own)
  GITHUB_REPOSITORY, RELEASE_TAG (default "binaries")
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.environ.get("BUILDERS_DIR", "builders"))
from lib_index import (SCHEMA, entry_key, load_index, load_index_v3, v3_size_error,  # noqa: E402
                       validate_entry)

INDEX = "index.json"
INDEX_V3 = "index-v3.json"
PREV = "index.prev.json"
SUMS = "SHA256SUMS"


def canon(entry: dict) -> str:
    """One stable rendering of a whole entry — the unit of comparison. Comparing a handful of
    fields would let an entry with the same digest but different provenance pass as 'ours'."""
    return json.dumps(entry, sort_keys=True, separators=(",", ":"))


READ_WAITS = (5, 10)      # seconds before the second and third try of a read; an upload has one try


class Release:
    """The rolling release, through `gh`. The one seam the tests replace."""

    def __init__(self, repo: str, tag: str):
        self.repo, self.tag = repo, tag

    def _gh(self, *args: str, waits: tuple = ()) -> bytes:
        for wait in (*waits, None):
            r = subprocess.run(["gh", *args], capture_output=True, check=False)
            if r.returncode == 0:
                return r.stdout
            if wait is None:
                raise RuntimeError(f"gh {' '.join(args)} failed: {r.stderr.decode()[:400]}")
            time.sleep(wait)

    def asset_names(self) -> list:
        out = self._gh("release", "view", self.tag, "--json", "assets", "--jq",
                       ".assets[].name", waits=READ_WAITS)
        return out.decode().split()

    def read_asset(self, name: str) -> bytes:
        meta = json.loads(self._gh("api", f"repos/{self.repo}/releases/tags/{self.tag}", waits=READ_WAITS))
        try:
            asset_id = next(a["id"] for a in meta["assets"] if a["name"] == name)
        except StopIteration:
            raise FileNotFoundError(name) from None
        return self._gh("api", "-H", "Accept: application/octet-stream",
                        f"repos/{self.repo}/releases/assets/{asset_id}", waits=READ_WAITS)

    def upload(self, path: Path) -> None:
        self._gh("release", "upload", self.tag, str(path), "--clobber")

    def delete(self, name: str) -> None:
        self._gh("release", "delete-asset", self.tag, name, "--yes")


def _validated(raw: bytes, what: str) -> dict:
    try:
        idx, err = load_index(json.loads(raw))
    except (ValueError, TypeError) as exc:
        raise SystemExit(f"FAIL: {what} is not a readable index ({exc})") from None
    if err:
        raise SystemExit(f"FAIL: {what}: {err}")
    for sid, entry in sorted(idx["stacks"].items()):
        bad = validate_entry(sid, entry)
        if bad:
            raise SystemExit(f"FAIL: {what}: {bad}")
    return idx


def rollback(stacks: list, snapshot: dict, expect: dict, release: Release) -> list:
    """Restore `stacks` from `snapshot`. Returns one report line per stack. Raises SystemExit
    on any refusal — nothing is uploaded unless every named stack can be restored."""
    live = _validated(release.read_asset(INDEX), "the live index")
    names = set(release.asset_names())
    report, changes = [], {}

    for sid in stacks:
        snap_entry = snapshot["stacks"].get(sid)
        if snap_entry is None:
            raise SystemExit(f"FAIL: {sid}: the snapshot has no entry to restore")
        live_entry = live["stacks"].get(sid)

        if live_entry is not None and canon(live_entry) == canon(snap_entry):
            report.append(f"{sid}: already the snapshot entry — verified no-op")
            continue

        want = expect.get(sid)
        if want is not None and (live_entry is None or canon(live_entry) != canon(want)):
            raise SystemExit(
                f"FAIL: {sid}: the live entry is not the one this attempt published — "
                f"someone else published in between. Refusing to replace it. "
                f"live={canon(live_entry)[:160] if live_entry else 'absent'}")

        fname = snap_entry["filename"]
        if fname not in names:
            raise SystemExit(f"FAIL: {sid}: the artifact {fname} is no longer published — "
                             "it cannot be restored")
        blob = release.read_asset(fname)
        got = hashlib.sha256(blob).hexdigest()
        if got != snap_entry["sha256"] or len(blob) != snap_entry["size"]:
            raise SystemExit(f"FAIL: {sid}: {fname} does not match the snapshot "
                             f"(sha256 {got[:9]} / {len(blob)} bytes)")
        changes[sid] = snap_entry
        report.append(f"{sid}: restore {fname[:24]}… ({snap_entry['sha256'][:9]})")

    if not changes:
        return report

    merged = {"schema": SCHEMA, "stacks": dict(live["stacks"])}
    merged["stacks"].update(changes)
    for sid, entry in sorted(merged["stacks"].items()):
        bad = validate_entry(sid, entry)
        if bad:
            raise SystemExit(f"FAIL: the merged index is not publishable: {bad}")

    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        (out / INDEX).write_text(json.dumps(merged, indent=2, sort_keys=True))
        (out / SUMS).write_text("".join(
            f"{merged['stacks'][s]['sha256']}  {merged['stacks'][s]['filename']}\n"
            for s in sorted(merged["stacks"])))
        release.upload(out / SUMS)
        release.upload(out / INDEX)          # the pointer switch — LAST, as in publish
        back = _validated(release.read_asset(INDEX), "the index read back after the rollback")
        for sid, entry in changes.items():
            if canon(back["stacks"].get(sid, {})) != canon(entry):
                raise SystemExit(f"FAIL: {sid}: the index read back is not what was written — "
                                 "the rollback is NOT confirmed")
    report.append(f"index read back and confirmed for: {', '.join(sorted(changes))}")
    return report


def validated_v3(raw: bytes, what: str) -> dict:
    try:
        idx, err = load_index_v3(json.loads(raw))
    except (ValueError, TypeError) as exc:
        raise SystemExit(f"FAIL: {what} is not a readable index ({exc})") from None
    if err:
        raise SystemExit(f"FAIL: {what}: {err}")
    return idx


def withdraw_v3(keys: dict, release: Release) -> list:
    """Remove each named entry from index-v3.json. Per key, in this order: the exact key is live
    -> remove it; absent, but the same filename + sha256 is live under another key -> FAIL (that
    is another publisher's entry); absent -> already withdrawn. Nothing is uploaded unless every
    key passes, and the upload is read back."""
    try:
        live = validated_v3(release.read_asset(INDEX_V3), "the live index-v3")
    except FileNotFoundError:
        raise SystemExit(f"FAIL: the release has no {INDEX_V3} -- nothing to withdraw "
                         "from") from None
    report, gone = [], []
    for sid in sorted(keys):
        for key in keys[sid]:
            history = live["stacks"].get(sid, [])
            if any(entry_key(e) == key for e in history):
                live["stacks"][sid] = [e for e in history if entry_key(e) != key]
                gone.append((sid, key))
                report.append(f"{sid}: withdraw {key[0][:24]}… ({key[2]})")
            elif any([e["filename"], e["sha256"]] == key[:2] for e in history):
                raise SystemExit(f"FAIL: {sid}: {key[0]} is live with other provenance than "
                                 f"{key[2]} -- another publisher's entry; refusing to withdraw it")
            else:
                report.append(f"{sid}: {key[0][:24]}… ({key[2]}) already withdrawn")
    if not gone:
        return report
    text = json.dumps(live, indent=2, sort_keys=True)     # as publish.sh writes it
    validated_v3(text.encode(), "the index-v3 after the withdrawal")
    err = v3_size_error(text)
    if err:
        raise SystemExit(f"FAIL: {err} -- refusing to withdraw; nothing was uploaded")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / INDEX_V3
        out.write_text(text)
        release.upload(out)
    back = validated_v3(release.read_asset(INDEX_V3),
                         "the index-v3 read back after the withdrawal")
    for sid, key in gone:
        if any(entry_key(e) == key for e in back["stacks"].get(sid, [])):
            raise SystemExit(f"FAIL: {sid}: {key[0]} is still live after the upload -- "
                             "the withdrawal is NOT confirmed")
    report.append(f"index-v3 read back, withdrawn: {', '.join(sorted({s for s, _ in gone}))}")
    return report


def _keys(raw: str, stacks: list):
    """KEYS_JSON as {stack: [key, ...]}, or None when it is malformed or names other stacks."""
    try:
        keys = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(keys, dict) or sorted(keys) != sorted(stacks):
        return None
    for klist in keys.values():
        if not isinstance(klist, list) or not klist or not all(
                isinstance(k, list) and len(k) == 4 and all(isinstance(x, str) for x in k)
                for k in klist):
            return None
    return keys


def main() -> int:
    stacks = [s.strip() for s in os.environ.get("STACKS", "").split(",") if s.strip()]
    if not stacks:
        print("FAIL: STACKS is empty — nothing to roll back", file=sys.stderr)
        return 2
    repo = os.environ["GITHUB_REPOSITORY"]
    release = Release(repo, os.environ.get("RELEASE_TAG", "binaries"))
    mode = os.environ.get("MODE", "").strip() or "restore"
    if mode == "withdraw-v3":
        keys = _keys(os.environ.get("KEYS_JSON", ""), stacks)
        if keys is None:
            print("FAIL: KEYS_JSON must be {stack: [[filename, sha256, fp, comp], ...]} for "
                  "exactly the STACKS", file=sys.stderr)
            return 2
        for line in withdraw_v3(keys, release):
            print(f"  {line}")
        return 0
    if mode != "restore":
        print(f"FAIL: unknown MODE {mode!r} (restore or withdraw-v3)", file=sys.stderr)
        return 2

    raw = os.environ.get("SNAPSHOT_JSON", "").strip()
    if raw:
        snapshot = _validated(raw.encode(), "the supplied snapshot")
    else:
        try:
            snapshot = _validated(release.read_asset(PREV), f"the published {PREV}")
        except FileNotFoundError:
            print(f"FAIL: no {PREV} is published and no SNAPSHOT_JSON was given",
                  file=sys.stderr)
            return 2

    expect_raw = os.environ.get("EXPECT_JSON", "").strip()
    expect = json.loads(expect_raw) if expect_raw else {}
    if not isinstance(expect, dict):
        print("FAIL: EXPECT_JSON must be an object {stack: entry}", file=sys.stderr)
        return 2
    if not expect:
        print("WARNING: no EXPECT_JSON — a foreign publish cannot be distinguished from the "
              "entry this attempt produced. Restoring anyway, as asked.")

    for line in rollback(stacks, snapshot, expect, release):
        print(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

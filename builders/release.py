#!/usr/bin/env python3
"""The rolling release, through `gh`: list, read, replace and delete its files; read a package in its own release.

    release.py <repo> <tag> <file>     put <file> into the release, replacing the one of that name

`gh release upload --clobber` deletes the live file BEFORE it uploads, so an upload that breaks off leaves the
release without it; for an index that means no box can install or update anything. `Release.upload` puts the new
file beside the live one first, as `new-<number>-<name>`, and then switches them with two short calls.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

# The releases that hold packages. The index and the waiting files are in the rolling release, `binaries`.
PACKAGE_RELEASES = ("binaries", "binaries-2")
READ_WAITS = (5, 10)      # seconds before the second and third try of a read; an upload has one try
SWITCH_WAITS = (2, 5, 15)     # and before the next tries of each step that switches two files


def package_url(repo: str, tag: str, filename: str) -> str:
    return f"https://github.com/{repo}/releases/download/{tag}/{filename}"


class Release:
    """The one seam the tests of rollback.py and publish_waiting.py replace."""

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

    def _ids(self, tag: str = "") -> dict:
        """{name: asset id} of every complete file in the release (or in the release `tag`): an upload that broke off
        leaves its name behind, in the state "starter"."""
        meta = json.loads(self._gh("api", f"repos/{self.repo}/releases/tags/{tag or self.tag}",
                                   waits=READ_WAITS))
        return {a["name"]: a["id"] for a in meta["assets"] if a.get("state") != "starter"}

    def asset_names(self) -> list:
        return list(self._ids())

    def read_asset(self, name: str, tag: str = "") -> bytes:
        ids = self._ids(tag)
        if name not in ids:
            raise FileNotFoundError(name)
        return self._gh("api", "-H", "Accept: application/octet-stream",
                        f"repos/{self.repo}/releases/assets/{ids[name]}", waits=READ_WAITS)

    def read_package(self, entry: dict) -> bytes:
        """The package of an index entry, from the release its `url` names. FileNotFoundError when that is none of
        PACKAGE_RELEASES or does not have the file."""
        for tag in PACKAGE_RELEASES:
            if entry["url"] == package_url(self.repo, tag, entry["filename"]):
                return self.read_asset(entry["filename"], tag)
        raise FileNotFoundError(entry["url"])

    def upload(self, path: Path) -> None:
        """Put `path` into the release under its own name. The live file goes only when the new one is complete and
        listed. No list is read after that: a late one could show the live file again."""
        name, beside = path.name, path.with_name(f"new-{time.time_ns()}-{path.name}")
        shutil.copyfile(path, beside)
        self._gh("release", "upload", self.tag, str(beside))
        for wait in (*SWITCH_WAITS, None):
            ids = self._ids()
            if beside.name in ids:
                break
            if wait is None:
                raise RuntimeError(f"{beside.name} is not listed; {name} is as it was -- run this again")
            time.sleep(wait)
        assets = f"repos/{self.repo}/releases/assets"
        rename = ("api", "-X", "PATCH", f"{assets}/{ids[beside.name]}", "-f", f"name={name}")
        print(f"should this end without {name} in the release, this puts it there: gh {' '.join(rename)}", flush=True)
        if name in ids:
            try:
                self._gh("api", "-X", "DELETE", f"{assets}/{ids[name]}", waits=SWITCH_WAITS)
            except RuntimeError as exc:
                if "HTTP 404" not in str(exc):      # 404: a try whose answer was lost has deleted it
                    raise
        try:
            self._gh(*rename, waits=SWITCH_WAITS)
        except RuntimeError:                        # or a try whose answer was lost has renamed it
            if json.loads(self._gh("api", f"{assets}/{ids[beside.name]}", waits=READ_WAITS))["name"] != name:
                raise

    def delete(self, name: str) -> None:
        self._gh("release", "delete-asset", self.tag, name, "--yes")


if __name__ == "__main__":
    Release(sys.argv[1], sys.argv[2]).upload(Path(sys.argv[3]))

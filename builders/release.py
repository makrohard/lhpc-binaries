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
        """Put `path` into the release under its own name. The live file goes only when the new one is complete. Each
        upload has a name of its own, so a list, however late, cannot show another file's id for it."""
        name, beside = path.name, path.with_name(f"new-{time.time_ns()}-{path.name}")
        shutil.copyfile(path, beside)
        self._gh("release", "upload", self.tag, str(beside))
        new = None
        for wait in (2, 5, 15, None):
            try:
                ids = self._ids()
                new = new or ids.get(beside.name)
                if new is None:
                    raise RuntimeError(f"{beside.name} is not listed yet")
                if ids.get(name) != new:        # else a try whose answer was lost has switched them
                    if name in ids:
                        try:
                            self._gh("api", "-X", "DELETE", f"repos/{self.repo}/releases/assets/{ids[name]}")
                        except RuntimeError as exc:
                            if "HTTP 404" not in str(exc):      # 404: an earlier try deleted it, the list is late
                                raise
                    self._gh("api", "-X", "PATCH", f"repos/{self.repo}/releases/assets/{new}", "-f", f"name={name}")
                return
            except RuntimeError as exc:
                if wait is None:
                    raise RuntimeError(f"{beside.name} is complete in the release but could not take the place of "
                                       f"{name}, which may be gone; see README, Rolling back: {exc}") from None
                time.sleep(wait)

    def delete(self, name: str) -> None:
        self._gh("release", "delete-asset", self.tag, name, "--yes")


if __name__ == "__main__":
    Release(sys.argv[1], sys.argv[2]).upload(Path(sys.argv[3]))

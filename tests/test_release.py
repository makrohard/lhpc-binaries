"""Replacing a file of the rolling release: whatever call breaks off, one complete index stays in it."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "builders"))
import release as release_mod  # noqa: E402

NAME = "index-v3.json"


class Hub(release_mod.Release):
    """The release's files behind the five calls `upload` makes. `fail` = {call: how often it fails}; with `lost`
    the call takes effect and only its answer is lost. `late` = so many lists still show the files as before the
    upload; `unseen` = the first so many lists lack a left-over new file."""

    def __init__(self, files, fail=None, lost=False, late=0, unseen=0):
        super().__init__("o/r", "binaries")
        self.files, self.fail, self.lost = dict(files), dict(fail or {}), lost
        self.ids = {n: 10 + i for i, n in enumerate(self.files)}
        self.late, self.before, self.unseen = late, dict(self.ids), unseen

    def _gh(self, *args, waits=()):
        call = (args[2] if args[:2] == ("api", "-X") else args[1] if args[0] == "release" else
                "GET" if "/assets/" in args[1] else "list")
        if call == "upload" and "--clobber" in args:    # gh deletes the file of that name first, then uploads
            self.files.pop(os.path.basename(args[3]), None)
            self.ids.pop(os.path.basename(args[3]), None)
        failing = self.fail.get(call, 0) > 0
        if failing:
            self.fail[call] -= 1
        if not failing or self.lost:
            out = self._answer(call, args)
        if failing:
            raise RuntimeError(f"HTTP 502 ({call})")
        return out

    def _answer(self, call, args):
        if call == "upload":
            path = args[3]
            self.files[os.path.basename(path)] = open(path).read()
            self.ids[os.path.basename(path)] = 99
            return ""
        if call == "list":
            ids, self.late = self.before if self.late else self.ids, max(self.late - 1, 0)
            if self.unseen:
                self.unseen, ids = self.unseen - 1, {n: i for n, i in ids.items() if n != f"new-{NAME}"}
            return json.dumps({"assets": [{"name": n, "id": i} for n, i in ids.items()]})
        name = {i: n for n, i in self.ids.items()}.get(int(args[1 if call == "GET" else 3].rpartition("/")[2]))
        if name is None:
            raise RuntimeError(f"HTTP 404 ({call})")
        if call == "GET":
            return "{}"
        content, asset = self.files.pop(name), self.ids.pop(name)
        if call == "PATCH":
            new = args[5].removeprefix("name=")
            assert new not in self.files, "GitHub refuses a name that is taken"
            self.files[new], self.ids[new] = content, asset
        return ""


@pytest.fixture
def new_index(tmp_path, monkeypatch):
    monkeypatch.setattr(release_mod.time, "sleep", lambda s: None)
    path = tmp_path / NAME
    path.write_text("new")
    return path


@pytest.mark.parametrize("files", [{NAME: "old"}, {}, {NAME: "old", f"new-{NAME}": "half"}],
                         ids=["replaced", "first", "left-over"])
def test_the_new_file_takes_the_name(new_index, files):
    hub = Hub(files)
    hub.upload(new_index)
    assert hub.files == {NAME: "new"}


@pytest.mark.parametrize("files", [{NAME: "old"}, {NAME: "old", f"new-{NAME}": "half"}], ids=["replaced", "left-over"])
def test_a_list_that_does_not_show_the_new_file_yet_is_read_again(new_index, files):
    hub = Hub(files, late=2)
    hub.upload(new_index)
    assert hub.files == {NAME: "new"}


@pytest.mark.parametrize("unseen", [0, 1], ids=["from-the-first-list", "from-the-second-list"])
def test_a_list_that_only_ever_shows_the_left_over_leaves_the_live_index(new_index, unseen):
    hub = Hub({NAME: "old", f"new-{NAME}": "half"}, late=99, unseen=unseen)
    with pytest.raises(RuntimeError, match=f"new-{NAME} is complete"):
        hub.upload(new_index)
    assert hub.files == {NAME: "old", f"new-{NAME}": "new"}


def test_an_upload_that_breaks_off_leaves_the_live_index(new_index):
    hub = Hub({NAME: "old"}, fail={"upload": 1})
    with pytest.raises(RuntimeError, match="502"):
        hub.upload(new_index)
    assert hub.files == {NAME: "old"}


@pytest.mark.parametrize("lost", [False, True], ids=["refused", "answer-lost"])
@pytest.mark.parametrize("call", ["list", "GET", "DELETE", "PATCH"])
def test_a_call_that_fails_during_the_switch_is_tried_again(new_index, call, lost):
    hub = Hub({NAME: "old"}, fail={call: 2 if not lost else 1}, lost=lost)
    hub.upload(new_index)
    assert hub.files == {NAME: "new"}


@pytest.mark.parametrize("call, left", [("DELETE", {NAME: "old", f"new-{NAME}": "new"}),
                                        ("PATCH", {f"new-{NAME}": "new"})])
def test_a_switch_that_never_works_names_the_complete_file_it_leaves(new_index, call, left):
    hub = Hub({NAME: "old"}, fail={call: 99})
    with pytest.raises(RuntimeError, match=f"new-{NAME} is complete"):
        hub.upload(new_index)
    assert hub.files == left


def test_a_file_whose_upload_broke_off_is_not_there(monkeypatch):
    rel = release_mod.Release("o/r", "binaries")
    monkeypatch.setattr(rel, "_gh", lambda *args, **kw: json.dumps({"assets": [
        {"name": "waiting-1.json", "id": 1, "state": "starter"}, {"name": NAME, "id": 2, "state": "uploaded"}]}))
    assert rel.asset_names() == [NAME]
    with pytest.raises(FileNotFoundError):
        rel.read_asset("waiting-1.json")


@pytest.mark.parametrize("tag, asset", [("binaries", "1"), ("binaries-2", "2")])
def test_a_package_is_read_in_the_release_its_url_names(monkeypatch, tag, asset):
    """Both releases have a file of that name. Only the named one is asked: `binaries-2` may not exist yet."""
    asked = []

    def gh(self, *args, waits=()):
        asked.append(args[-1])
        if "/tags/" in args[-1]:
            return json.dumps({"assets": [{"name": "p", "id": {"binaries": 1, "binaries-2": 2}[args[-1].split("/")[-1]]}]})
        return args[-1].encode()
    monkeypatch.setattr(release_mod.Release, "_gh", gh)
    entry = {"filename": "p", "url": f"https://github.com/o/r/releases/download/{tag}/p"}
    assert release_mod.Release("o/r", "binaries").read_package(entry) == f"repos/o/r/releases/assets/{asset}".encode()
    assert asked[:-1] == [f"repos/o/r/releases/tags/{tag}"]

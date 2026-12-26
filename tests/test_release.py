"""Replacing a file of the rolling release: whatever call breaks off, one complete index stays in it."""
import itertools
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "builders"))
import release as release_mod  # noqa: E402

NAME = "index-v3.json"


class Hub(release_mod.Release):
    """The release's files behind the four calls `upload` makes. `fail` = {call: how often it fails}; with `lost`
    the call takes effect and only its answer is lost. `late` = the lists, by number, that show the files as they
    were `before` the upload."""

    def __init__(self, files, fail=None, lost=False, late=()):
        super().__init__("o/r", "binaries")
        self.files, self.fail, self.lost, self.number = dict(files), dict(fail or {}), lost, itertools.count(10)
        self.ids = {n: next(self.number) for n in self.files}
        self.late, self.before, self.lists = late, dict(self.ids), 0

    def _gh(self, *args, waits=()):
        call = args[2] if args[:2] == ("api", "-X") else args[1] if args[0] == "release" else "list"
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
            if os.path.basename(path) in self.files:
                raise RuntimeError("HTTP 422 (already_exists)")
            self.files[os.path.basename(path)] = open(path).read()
            self.ids[os.path.basename(path)] = next(self.number)
            return ""
        if call == "list":
            self.lists += 1
            ids = self.before if self.lists in self.late else self.ids
            return json.dumps({"assets": [{"name": n, "id": i} for n, i in ids.items()]})
        name = {i: n for n, i in self.ids.items()}.get(int(args[3].rpartition("/")[2]))
        if name is None:
            raise RuntimeError(f"HTTP 404 ({call})")
        new = args[5].removeprefix("name=") if call == "PATCH" else ""
        assert new not in self.files or new == name, "nobody has seen what GitHub does with a name that is taken"
        content, asset = self.files.pop(name), self.ids.pop(name)
        if new:
            self.files[new], self.ids[new] = content, asset
        return ""


@pytest.fixture
def new_index(tmp_path, monkeypatch):
    monkeypatch.setattr(release_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(release_mod.time, "time_ns", itertools.count(7).__next__)
    path = tmp_path / NAME
    path.write_text("new")
    return path


@pytest.mark.parametrize("files", [{NAME: "old"}, {}], ids=["replaced", "first"])
def test_the_new_file_takes_the_name(new_index, files):
    hub = Hub(files)
    hub.upload(new_index)
    assert hub.files == {NAME: "new"}


@pytest.mark.parametrize("refused", [0, 1], ids=["", "first-rename-refused"])
@pytest.mark.parametrize("late", [(1,), (1, 2), (2, 3), range(2, 99)], ids=str)
def test_a_late_list_never_costs_the_index(new_index, late, refused):
    """Whatever late lists show, the file an earlier upload left or the index that is deleted already, the new one gets
    the name."""
    hub = Hub({NAME: "old"}, fail={"DELETE": 4})
    with pytest.raises(RuntimeError):
        hub.upload(new_index)
    assert len(hub.files) == 2 and hub.files[NAME] == "old"
    hub.fail, hub.late, hub.before, hub.lists = {"PATCH": refused}, late, dict(hub.ids), 0
    new_index.write_text("newer")
    hub.upload(new_index)
    assert hub.files[NAME] == "newer" and hub.fail == {"PATCH": 0}


def test_lists_that_never_show_the_new_file_leave_the_live_index(new_index):
    hub = Hub({NAME: "old"}, late=range(99))
    with pytest.raises(RuntimeError, match=f"new-7-{NAME} is complete"):
        hub.upload(new_index)
    assert hub.files == {NAME: "old", f"new-7-{NAME}": "new"}


def test_an_upload_that_breaks_off_leaves_the_live_index(new_index):
    hub = Hub({NAME: "old"}, fail={"upload": 1})
    with pytest.raises(RuntimeError, match="502"):
        hub.upload(new_index)
    assert hub.files == {NAME: "old"}


@pytest.mark.parametrize("lost", [False, True], ids=["refused", "answer-lost"])
@pytest.mark.parametrize("call", ["list", "DELETE", "PATCH"])
def test_a_call_that_fails_during_the_switch_is_tried_again(new_index, call, lost):
    hub = Hub({NAME: "old"}, fail={call: 2 if not lost else 1}, lost=lost)
    hub.upload(new_index)
    assert hub.files == {NAME: "new"} and hub.fail == {call: 0}


@pytest.mark.parametrize("call, left", [("DELETE", {NAME: "old", f"new-7-{NAME}": "new"}),
                                        ("PATCH", {f"new-7-{NAME}": "new"})])
def test_a_switch_that_never_works_names_the_complete_file_it_leaves(new_index, call, left):
    hub = Hub({NAME: "old"}, fail={call: 99})
    with pytest.raises(RuntimeError, match=f"new-7-{NAME} is complete"):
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

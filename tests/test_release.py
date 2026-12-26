"""Replacing a file of the rolling release: whatever call breaks off, one complete index stays in it."""
import itertools
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "builders"))
import release as release_mod  # noqa: E402

NAME = "index-v3.json"


class Hub(release_mod.Release):
    """The release's files behind the `gh` calls `upload` makes. `fail` = {call: how often it fails}; with `lost`
    the call takes effect and only its answer is lost. `late` = the lists, by number, that show the files as they
    were `before` the upload."""
    last = None     # the one whose files `gh` works on

    def __init__(self, files, fail=None, lost=False, late=()):
        super().__init__("o/r", "binaries")
        self.files, self.fail, self.lost, self.number = dict(files), dict(fail or {}), lost, itertools.count(10)
        self.ids = {n: next(self.number) for n in self.files}
        self.late, self.before, self.lists = late, dict(self.ids), 0
        self.seen, self.at = [], lambda call: None      # the calls so far; a test's own step when a call comes in
        Hub.last = self

    def run(self, cmd, **kw):
        """subprocess.run of one `gh` command."""
        args = cmd[1:]
        call = args[2] if args[:2] == ["api", "-X"] else args[1] if args[0] == "release" else \
            "list" if "/tags/" in args[1] else "GET"
        self.seen.append(call)
        self.at(call)
        if call == "upload" and "--clobber" in args:    # gh deletes the file of that name first, then uploads
            self.files.pop(os.path.basename(args[3]), None)
            self.ids.pop(os.path.basename(args[3]), None)
        failing, out, err = self.fail.get(call, 0) > 0, "", ""
        if failing:
            self.fail[call] -= 1
        if not failing or self.lost:
            try:
                out = self._answer(call, args)
            except RuntimeError as exc:
                err = str(exc)
        if failing:
            err = f"HTTP 502 ({call})"
        return subprocess.CompletedProcess(cmd, int(bool(err)), out.encode(), err.encode())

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
        name = {i: n for n, i in self.ids.items()}.get(int(args[1 if call == "GET" else 3].rpartition("/")[2]))
        if name is None:
            raise RuntimeError(f"HTTP 404 ({call})")
        if call == "GET":
            return json.dumps({"name": name})
        new = args[5].removeprefix("name=") if call == "PATCH" else ""
        assert new not in self.files or new == name, "nobody has seen what GitHub does with a name that is taken"
        if new == name:
            raise RuntimeError("HTTP 422 (the name it has already)")    # the worse of two answers GitHub may give
        content, asset = self.files.pop(name), self.ids.pop(name)
        if new:
            self.files[new], self.ids[new] = content, asset
        return ""


@pytest.fixture
def new_index(tmp_path, monkeypatch):
    monkeypatch.setattr(release_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(release_mod.subprocess, "run", lambda cmd, **kw: Hub.last.run(cmd))
    monkeypatch.setattr(release_mod.time, "time_ns", itertools.count(7).__next__)
    path = tmp_path / NAME
    path.write_text("new")
    return path


@pytest.mark.parametrize("files", [{NAME: "old"}, {}], ids=["replaced", "first"])
def test_the_new_file_takes_the_name(new_index, files):
    hub = Hub(files)
    hub.upload(new_index)
    assert hub.files == {NAME: "new"}


@pytest.mark.parametrize("late", [(), (1,), (1, 2, 3)], ids=len)
def test_a_late_list_never_costs_the_index(new_index, late):
    """The switch starts when a list shows the new file, and no list is read after that: with an earlier upload's file
    left there too, the new one gets the name."""
    hub = Hub({NAME: "old", f"new-5-{NAME}": "left"}, late=late, fail={"PATCH": 1})
    hub.upload(new_index)
    assert hub.files == {NAME: "new", f"new-5-{NAME}": "left"} and hub.lists == len(late) + 1


def test_lists_that_never_show_the_new_file_leave_the_live_index(new_index):
    hub = Hub({NAME: "old"}, late=range(99))
    with pytest.raises(RuntimeError, match=f"new-7-{NAME} is not listed"):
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
    hub = Hub({NAME: "old"}, fail={call: 1 if lost else 2 if call == "list" else 3}, lost=lost)
    hub.upload(new_index)
    assert hub.files == {NAME: "new"} and hub.fail == {call: 0}


@pytest.mark.parametrize("call, left", [("DELETE", {NAME: "old", f"new-7-{NAME}": "new"}),
                                        ("PATCH", {f"new-7-{NAME}": "new"})])
def test_a_switch_that_never_works_has_named_the_command_that_ends_it(new_index, capsys, call, left):
    """Printed before the live file goes, so it stands in the job's log also when the runner dies in between."""
    hub, printed = Hub({NAME: "old"}, fail={call: 99}), []
    hub.at = lambda c: c == "DELETE" and printed.append(capsys.readouterr().out)
    with pytest.raises(RuntimeError, match=f"-X {call} "):
        hub.upload(new_index)
    assert hub.files == left
    command = printed[0].split(": gh ")[1].split()      # what the log had when the first deletion came in
    hub.fail = {}
    if call == "PATCH":
        assert hub.run(["gh", *command]).returncode == 0 and hub.files == {NAME: "new"}


def test_a_deletion_that_took_effect_counts_at_its_first_404(new_index):
    """Its answer was lost, the next tries get 404 and the last one a 502: the rename follows the first 404."""
    hub = Hub({NAME: "old"}, fail={"DELETE": 1}, lost=True)
    hub.at = lambda call: hub.seen.count("DELETE") == 4 and hub.fail.update(DELETE=1)
    hub.upload(new_index)
    assert hub.files == {NAME: "new"} and hub.seen[-3:] == ["DELETE", "DELETE", "PATCH"]


def test_a_rename_that_gets_404_is_no_success(new_index):
    """A 404 is taken as done for the deletion alone: here the new file is gone before its rename."""
    hub = Hub({NAME: "old"})
    hub.at = lambda call: call == "PATCH" and hub.ids.pop(f"new-7-{NAME}", None)
    with pytest.raises(RuntimeError, match="HTTP 404"):
        hub.upload(new_index)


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

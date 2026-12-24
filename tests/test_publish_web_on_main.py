"""A dev meshtastic-web entry names a client commit the build chose. publish.sh once only checked that upstream
SERVES it, and GitHub serves any commit of the repo network, a fork's pull-request head too. The commit must now
be on upstream main. This runs publish.sh's own dev-branch block (and its helper) against a local upstream that,
like GitHub, serves an unmerged side commit by sha."""
import os
import pathlib
import re
import subprocess

PUBLISH = pathlib.Path(__file__).resolve().parents[1] / "builders" / "publish.sh"


def _git(cwd, *args, env):
    return subprocess.run(["git", "-C", str(cwd), *args], env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def _env(tmp_path):
    return {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t"}


def _upstream(tmp_path, tag_main=False):
    """A bare upstream: main = c1 <- c2, a side commit off c1 under a pull-request ref, an annotated tag on c1 (its
    object is no commit); with tag_main also a TAG named main on the side commit (git prefers it over the branch)."""
    env = _env(tmp_path)
    work, bare = tmp_path / "work", tmp_path / "up.git"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], env=env, check=True)
    shas = {}
    for name in ("c1", "c2"):
        (work / "f").write_text(name)
        _git(work, "add", "f", env=env)
        _git(work, "commit", "-q", "-m", name, env=env)
        shas[name] = _git(work, "rev-parse", "HEAD", env=env)
    _git(work, "checkout", "-q", "-b", "side", shas["c1"], env=env)
    (work / "g").write_text("side")
    _git(work, "add", "g", env=env)
    _git(work, "commit", "-q", "-m", "side", env=env)
    shas["side"] = _git(work, "rev-parse", "HEAD", env=env)
    _git(work, "tag", "-a", "-m", "on c1", "v1", shas["c1"], env=env)
    shas["tagobj"] = _git(work, "rev-parse", "v1", env=env)
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], env=env, check=True)
    _git(bare, "config", "uploadpack.allowAnySHA1InWant", "true", env=env)
    _git(work, "push", "-q", str(bare), "main", "side:refs/pull/1/head", "v1", env=env)
    if tag_main:
        _git(work, "push", "-q", str(bare), "side:refs/tags/main", env=env)
    return f"file://{bare}", shas, env


def _helper():
    m = re.search(r"^web_commit_on_main\(\) \{.*?^\}\n", PUBLISH.read_text(), re.S | re.M)
    return f'source "{PUBLISH.parent}/retry.sh"\n' + m.group(0) if m else ""


def _dev_block():
    """publish.sh's dev-channel web check, as it runs: from the webcheck init to the closing fi."""
    m = re.search(r'^    git init -q "\$LHPC_SRC/webcheck"\n.*?(?=^  fi\n)', PUBLISH.read_text(), re.S | re.M)
    assert m, "publish.sh's dev web check moved"
    return m.group(0)


def _run_block(tmp_path, up, commit, env, name):
    src = tmp_path / name
    src.mkdir()
    script = "set -euo pipefail\n" + _helper() + _dev_block()
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                          env={**env, "WEB_UP": up, "LHPC_SRC": str(src), "WEB_COMMIT": commit})


def test_dev_web_commit_must_be_on_upstream_main(tmp_path):
    up, shas, env = _upstream(tmp_path)
    ok = _run_block(tmp_path, up, shas["c1"], env, "a")   # main~1: main moved after the build
    assert ok.returncode == 0, ok.stderr
    side = _run_block(tmp_path, up, shas["side"], env, "b")   # served by sha, never merged
    assert side.returncode == 4 and "is not on upstream main" in side.stderr, (side.returncode, side.stderr)
    tag = _run_block(tmp_path, up, shas["tagobj"], env, "c")   # a tag object peeling to main~1 is no commit
    assert tag.returncode == 4 and "is not on upstream main" in tag.stderr, (tag.returncode, tag.stderr)


def test_a_tag_named_main_does_not_stand_for_the_branch(tmp_path):
    up, shas, env = _upstream(tmp_path, tag_main=True)
    side = _run_block(tmp_path, up, shas["side"], env, "a")
    assert side.returncode == 4 and "is not on upstream main" in side.stderr, (side.returncode, side.stderr)
    c2 = _run_block(tmp_path, up, shas["c2"], env, "b")
    assert c2.returncode == 0, c2.stderr


def test_helper_accepts_main_and_its_ancestors_only(tmp_path):
    up, shas, env = _upstream(tmp_path)
    helper = _helper()
    assert helper, "publish.sh has no web_commit_on_main"
    for name, want in (("c2", 0), ("c1", 0), ("side", 1), ("tagobj", 1)):
        d = tmp_path / f"u-{name}"
        subprocess.run(["git", "init", "-q", str(d)], env=env, check=True)
        r = subprocess.run(["bash", "-c", helper + 'web_commit_on_main "$@"', "x", str(d), up, shas[name]],
                           env=env, capture_output=True, text=True, timeout=60)
        assert (r.returncode != 0) == bool(want), (name, r.returncode, r.stderr)

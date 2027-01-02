"""build.yml's input `proof` runs every job of a build but never publishes: two locks, each alone. And the jobs start
the container that builders/containers.env pins for the target (that file moves by a commit, without a workflow file)."""
import json
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILD_YML = (ROOT / ".github" / "workflows" / "build.yml").read_text()
STACKS = ("daemon", "meshtastic", "meshcom", "meshtastic-web")


# ---- lock 1: the publish job does not run ----

def _value(expression, branch="main", **inputs):
    """An expression of the workflow, evaluated: its operators are the same in Python but for their names."""
    for github, python in (("&&", " and "), ("||", " or "), ("!(", "not ("), ("github.event.inputs.", "inputs."),
                           ("github.ref_name", "branch")):
        expression = expression.replace(github, python)
    given = {"source_commit": "", "smoke_test": "true", "proof": "false", "target": "aarch64-trixie", **inputs}
    return eval(" ".join(expression.split()), {"inputs": type("Inputs", (), given), "branch": branch})   # noqa: S307


def _publishes(**inputs):
    return _value(re.search(r"^  publish:\n.*?^    if: >-\n(.*?)^    \S", BUILD_YML, re.S | re.M).group(1), **inputs)


@pytest.mark.parametrize("stack", STACKS)
def test_a_proof_never_reaches_the_publish_job(stack):
    assert _publishes(stack=stack) and not _publishes(stack=stack, proof="true")


# ---- its queue ----

def _queue(**inputs):
    group = re.search(r"^concurrency:\n  group: (.*)\n", BUILD_YML, re.M).group(1)
    return re.sub(r"\$\{\{(.*?)\}\}", lambda m: _value(m.group(1), **inputs), group)


def test_a_proof_waits_only_for_builds_of_its_own_branch():
    """Nobody stops a proof that hangs: a release's build and the proof of another tool do not wait for it."""
    release = _queue(stack="meshtastic-web")
    assert release == _queue(stack="meshtastic-web", branch="v1") == "build-meshtastic-web-aarch64-trixie"
    proofs = [_queue(stack="meshtastic-web", branch=b, proof="true") for b in ("bot/tool-node", "bot/tool-jdk")]
    assert len({release, *proofs}) == 3


# ---- lock 2: the mark in the fragment, whatever the workflow does ----

@pytest.mark.requires_zstd
@pytest.mark.parametrize("proof, refusal", [
    ("true", "the fragment is a diagnostic build"), ("false", "EXPECTED_LHPC_COMMIT is not a 40-hex sha")])
def test_publish_sh_refuses_the_daemon_of_a_proof_by_its_mark(tmp_path, proof, refusal):
    """The fragment is the one lib-build.sh writes; without `proof` publish.sh goes on to its next check."""
    for d in ("out", "stage", "lhpc/core"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "stage" / "f").write_text("x")
    (tmp_path / "lhpc" / "core" / "manifest.py").write_text(textwrap.dedent("""\
        from types import SimpleNamespace as N
        def load_manifest():
            return [N(id="daemon", components=[N(id="loraham-daemon", source=N(pin_commit="a" * 40))])]
        """))
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(tmp_path), "BUILDERS_DIR": str(ROOT / "builders"),
           "PY": "python3", "DIST": str(tmp_path / "out"), "LHPC_COMMIT": "c" * 40, "TARGET": "aarch64-trixie",
           "TARGET_OS": "trixie", "PROOF": proof}
    packed = subprocess.run(["bash", "-euo", "pipefail", "-c", f"source '{ROOT}/builders/lib-build.sh'; "
                             f"pack_and_fragment daemon '{tmp_path}/stage' {'a' * 40} mandatory passed libc6"],
                            env=env, capture_output=True, text=True, timeout=60)
    assert packed.returncode == 0, packed.stderr
    frag = json.loads((tmp_path / "out" / "daemon.frag.json").read_text())
    assert frag.get("diagnostic") is (True if proof == "true" else None) and frag["extract_to"] == "runtime-root"
    published = subprocess.run(["bash", str(ROOT / "builders" / "publish.sh"), str(tmp_path / "out")], env={
        "PATH": os.environ["PATH"], "GITHUB_REPOSITORY": "o/r", "EXPECTED_STACK": "daemon",
        "EXPECTED_BUILDER_COMMIT": "b" * 40, "EXPECTED_LHPC_COMMIT": "not-a-sha", "EXPECTED_CONTAINER_DIGEST": "d"},
        capture_output=True, text=True, timeout=60)
    assert published.returncode == 4 and refusal in published.stderr


# ---- the container ----

def _step(name):
    """(the variables that one step of build.yml gives the dispatched target to, its `run:` block)."""
    head, body = re.search(r"^      - name: " + re.escape(name) + r"(.*?)^        run: \|\n(.*?)(?=^ {0,8}\S|\Z)",
                           BUILD_YML, re.S | re.M).groups()
    return (re.findall(r"^          (\w+): \$\{\{ github\.event\.inputs\.target \}\}$", head, re.M),
            re.sub(r"\$\{\{.*?\}\}", "x", textwrap.dedent(body)))


def _run(tmp_path, step, **env):
    """Run one step's own script, with a `docker` and a publish.sh that only say what they were given: (the result, that)."""
    shutil.copytree(ROOT / "builders", tmp_path / "builders")
    (tmp_path / "builders" / "containers.env").write_text("".join(f"{k}={v}\n" for k, v in PINS.items()))
    (tmp_path / "builders" / "publish.sh").write_text('echo "publish $EXPECTED_CONTAINER_DIGEST" >> "$LOG"\n')
    (tmp_path / "docker").write_text('#!/bin/sh\necho "$@" >> "$LOG"\n')
    (tmp_path / "docker").chmod(0o755)
    log = tmp_path / "log"
    log.touch()
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "LOG": str(log), "RUNNER_TEMP": str(tmp_path), **env}
    r = subprocess.run(["bash", "-c", step], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    return r, log.read_text()


PINS = {"trixie": "debian@sha256:" + "1" * 64, "resolute": "ubuntu@sha256:" + "2" * 64}


@pytest.mark.parametrize("target, os_", [("aarch64-trixie", "trixie"), ("amd64-trixie", "trixie"),
                                         ("amd64-resolute", "resolute")])
@pytest.mark.parametrize("step", ["Build in the target's container", "Clean-runtime test",
                                  "Offline rebuild from the source companion", "Validate + publish"])
def test_every_job_takes_its_targets_container_from_containers_env(tmp_path, step, target, os_):
    told, script = _step(step)
    r, said = _run(tmp_path, script, PROOF="false", **dict.fromkeys(told, target))
    assert r.returncode == 0 and set(re.findall(r"\w+@sha256:\d+", said)) == {PINS[os_]}, r.stderr + said


@pytest.mark.parametrize("proof, smoke, stack, runs", [
    ("true", "true", "daemon", True), ("true", "false", "daemon", False), ("true", "true", "plumbing-check", False),
    ("false", "false", "daemon", True), ("false", "true", "plumbing-check", True),
], ids=["proof", "without-smoke", "without-a-stack", "no-proof-without-smoke", "no-proof-without-a-stack"])
def test_a_proof_without_its_tests_is_refused_before_anything_runs(tmp_path, proof, smoke, stack, runs):
    r, said = _run(tmp_path, _step("Build in the target's container")[1], PROOF=proof, SMOKE_TEST=smoke, STACK=stack)
    assert (r.returncode, bool(said)) == ((0, True) if runs else (2, False)), r.stderr
    assert ("proves nothing" in r.stderr) != runs


def test_containers_env_pins_a_container_for_every_target_and_build_yml_pins_none():
    assert "@sha256:" not in BUILD_YML
    targets = re.search(r"^      target:.*?options: \[(.*?)\]", BUILD_YML, re.S | re.M).group(1).split(", ")
    for target in targets:
        r = subprocess.run(["bash", "-c", f"source '{ROOT}/builders/target.sh'; target_container"],
                           env={"PATH": os.environ["PATH"], "TARGET": target}, capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr

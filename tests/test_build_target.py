"""builders/target.sh: the build target names its CPU and userland, the container is checked against both, and
only the Pi target gets the Raspberry Pi archive (a PC's runtime test must not find a library only that archive has)."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TARGET_SH = ROOT / "builders" / "target.sh"


def _sh(tmp_path, target, script, machine="x86_64", codename="trixie"):
    """`script` after sourcing target.sh with TARGET, a `uname` that prints `machine` and an os-release file."""
    (tmp_path / "bin").mkdir(exist_ok=True)
    (tmp_path / "bin" / "uname").write_text(f"#!/bin/sh\necho {machine}\n")
    (tmp_path / "bin" / "uname").chmod(0o755)
    (tmp_path / "os-release").write_text(f'ID=x\nVERSION_CODENAME="{codename}"\n' if codename else "ID=x\n")
    env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "OS_RELEASE": str(tmp_path / "os-release")}
    if target is not None:
        env["TARGET"] = target
    return subprocess.run(["bash", "-c", f'source "{TARGET_SH}"; {script}'], env=env, capture_output=True,
                          text=True, timeout=30)


def test_each_target_names_its_cpu_and_os(tmp_path):
    for target, arch, os_ in (("aarch64-trixie", "aarch64", "trixie"), ("amd64-trixie", "amd64", "trixie"),
                              ("amd64-resolute", "amd64", "resolute"), (None, "aarch64", "trixie")):
        r = _sh(tmp_path, target, 'echo "$TARGET $TARGET_ARCH $TARGET_OS"')
        assert r.returncode == 0 and r.stdout.split() == [target or "aarch64-trixie", arch, os_], r.stderr


def test_an_unknown_target_is_refused(tmp_path):
    r = _sh(tmp_path, "x86_64-trixie", "echo reached")
    assert r.returncode == 4 and "unknown target 'x86_64-trixie'" in r.stderr and "reached" not in r.stdout


@pytest.mark.parametrize("pins, image", [
    ("trixie=debian@sha256:{d}\nresolute=ubuntu@sha256:{u}\n", "ubuntu@sha256:{u}"),
    ("trixie=debian@sha256:{d}\n", ""),                                                # no line for it
    ("resolute=ubuntu@sha256:{u}\nresolute=ubuntu@sha256:{d}\n", ""),                  # two
    ("resolute=ubuntu@sha256:{u}\nresolute=\n", ""),                                   # the second one empty
    ("resolute=ubuntu:26.04\n", ""), ("resolute=ubuntu@sha256:{u}0\n", ""),            # not pinned by digest
    ("#resolute=ubuntu@sha256:{u}\n", ""),
], ids=["pinned", "missing", "twice", "twice-once-empty", "a-tag", "too-long", "commented"])
def test_a_target_has_exactly_one_digest_pinned_container(tmp_path, pins, image):
    digests = {"d": "d" * 64, "u": "e" * 64}
    (tmp_path / "containers.env").write_text("# a comment\n" + pins.format(**digests))
    (tmp_path / "target.sh").write_text(TARGET_SH.read_text())
    r = _sh(tmp_path, "amd64-resolute", f'source "{tmp_path}/target.sh"; target_container')
    assert r.stdout.strip() == image.format(**digests)
    assert r.returncode == (0 if image else 4) and bool(r.stderr) == (not image), r.stderr


def test_the_container_must_be_the_target(tmp_path):
    ok = _sh(tmp_path, "amd64-resolute", "target_check", machine="x86_64", codename="resolute")
    assert ok.returncode == 0 and ok.stdout.strip() == "target: amd64-resolute (x86_64, resolute)", ok.stderr
    assert _sh(tmp_path, "aarch64-trixie", "target_check", machine="aarch64").returncode == 0
    for target, machine, codename, why in (
            ("amd64-trixie", "aarch64", "trixie", "needs a amd64 container, this one is aarch64"),
            ("aarch64-trixie", "x86_64", "trixie", "needs a aarch64 container, this one is x86_64"),
            ("amd64-resolute", "x86_64", "trixie", "needs a resolute userland, this one is 'trixie'"),
            ("amd64-trixie", "x86_64", "", "needs a trixie userland, this one is 'unknown'")):
        r = _sh(tmp_path, target, "target_check; echo reached", machine=machine, codename=codename)
        assert r.returncode == 4 and why in r.stderr and "reached" not in r.stdout, (target, r.stderr)


def test_a_pc_builds_every_stack_but_the_web_client(tmp_path):
    for target in ("aarch64-trixie", "amd64-trixie", "amd64-resolute"):
        for stack in ("daemon", "meshtastic", "meshcom"):
            r = _sh(tmp_path, target, f"target_stack_check {stack}; echo reached")
            assert r.returncode == 0 and r.stdout.strip() == "reached", (stack, target, r.stderr)
    assert _sh(tmp_path, "aarch64-trixie", "target_stack_check meshtastic-web").returncode == 0
    for target in ("amd64-trixie", "amd64-resolute"):
        r = _sh(tmp_path, target, "target_stack_check meshtastic-web; echo reached")
        assert r.returncode == 4 and "reached" not in r.stdout, (target, r.stderr)
        assert r.stderr.strip() == f"FAIL: meshtastic-web is built for aarch64-trixie only (target {target})"


LHPC_REF = "0123456789abcdef0123456789abcdef01234567"
ARCHIVE = ("deb [signed-by=/usr/share/keyrings/raspberrypi-archive.asc] http://archive.raspberrypi.com/debian trixie "
           "main\n")


def _entry(tmp_path, entry, target, stack, machine, codename):
    """builders/<entry> run as the container runs it, under a scratch FS_ROOT (its builders and keyrings this repo's),
    with a `uname` that prints `machine`, an apt-get that records its calls, and a git that records and fails with
    97: build.sh stops at its first git call (after the archive step; tried 3 times, without the waits), runtime-test.sh at the web stack's diagnostic
    exit. Returns (completed process, recorded calls, FS_ROOT)."""
    root, bin_ = tmp_path / "root", tmp_path / "bin"
    for d in (root / "etc" / "apt" / "sources.list.d", root / "out", bin_):
        d.mkdir(parents=True, exist_ok=True)
    (root / "builders").symlink_to(ROOT / "builders")
    (root / "keyrings").symlink_to(ROOT / "keyrings")
    log = tmp_path / "calls.log"
    for name, rc in (("apt-get", 0), ("git", 97)):
        (bin_ / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit {rc}\n')
        (bin_ / name).chmod(0o755)
    (bin_ / "uname").write_text(f"#!/bin/sh\necho {machine}\n")
    (bin_ / "uname").chmod(0o755)
    (tmp_path / "os-release").write_text(f'ID=x\nVERSION_CODENAME="{codename}"\n')
    (root / "out" / f"{stack}.frag.json").write_text(f'{{"stack": "{stack}", "target": "{target}"}}\n')
    env = {"PATH": f"{bin_}:{os.environ['PATH']}", "FS_ROOT": str(root), "OS_RELEASE": str(tmp_path / "os-release"),
           "TARGET": target, "STACK": stack, "LHPC_REF": LHPC_REF, "SMOKE_TEST": "false",
           "RETRY_DELAY": "0"}
    r = subprocess.run(["bash", str(root / "builders" / entry)], env=env, capture_output=True, text=True, timeout=60)
    return r, (log.read_text().splitlines() if log.exists() else []), root


def _archive(root):
    """What the archive step wrote under FS_ROOT: (the sources line, the key is there)."""
    lst = root / "etc" / "apt" / "sources.list.d" / "raspi.list"
    return (lst.read_text() if lst.exists() else None,
            (root / "usr" / "share" / "keyrings" / "raspberrypi-archive.asc").exists())


BASE = ("apt-get install -y --no-install-recommends git ca-certificates curl python3 python3-venv python3-pip xz-utils "
        "zstd file build-essential cmake")
CLONE = "git clone --quiet --no-checkout https://github.com/makrohard/loraham-pi-control.git /opt/lhpc-src"


@pytest.mark.parametrize("target, machine, codename, archive, calls", [
    ("aarch64-trixie", "aarch64", "trixie", (ARCHIVE, True), ["apt-get update -qq", BASE, "apt-get update -qq", *[CLONE] * 3]),
    ("amd64-trixie", "x86_64", "trixie", (None, False), ["apt-get update -qq", BASE, *[CLONE] * 3]),
    ("amd64-resolute", "x86_64", "resolute", (None, False), ["apt-get update -qq", BASE, *[CLONE] * 3]),
])
def test_the_build_entry_checks_the_target_then_adds_the_archive_for_the_pi_only(tmp_path, target, machine, codename,
                                                                                 archive, calls):
    r, seen, root = _entry(tmp_path, "build.sh", target, "daemon", machine, codename)
    assert r.returncode == 97, r.stderr                                   # stopped at the first git call
    assert f"target: {target} ({machine}, {codename})" in r.stdout.splitlines()
    assert seen == calls and _archive(root) == archive
    assert (f"no Raspberry Pi archive for {target}" in r.stdout.splitlines()) is (archive[0] is None)


@pytest.mark.parametrize("stack, target, machine, why", [
    ("meshtastic-web", "amd64-trixie", "x86_64",
     "FAIL: meshtastic-web is built for aarch64-trixie only (target amd64-trixie)"),
    ("daemon", "aarch64-trixie", "x86_64", "FAIL: target aarch64-trixie needs a aarch64 container, this one is x86_64"),
])
def test_the_build_entry_refuses_before_any_package_step(tmp_path, stack, target, machine, why):
    r, seen, root = _entry(tmp_path, "build.sh", target, stack, machine, "trixie")
    assert (r.returncode, r.stderr.strip().splitlines()[-1]) == (4, why)
    assert seen == [] and _archive(root) == (None, False)


@pytest.mark.parametrize("target, machine, codename, archive", [
    ("aarch64-trixie", "aarch64", "trixie", (ARCHIVE, True)),
    ("amd64-trixie", "x86_64", "trixie", (None, False)),
    ("amd64-resolute", "x86_64", "resolute", (None, False)),
])
def test_the_runtime_test_entry_checks_the_target_then_adds_the_archive_for_the_pi_only(tmp_path, target, machine,
                                                                                        codename, archive):
    r, _seen, root = _entry(tmp_path, "runtime-test.sh", target, "meshtastic-web", machine, codename)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines()[-1] == "RUNTIME-TEST: smoke skipped (diagnostic build)"
    assert _archive(root) == archive


def test_the_runtime_test_entry_refuses_a_container_that_is_not_the_target(tmp_path):
    r, _seen, root = _entry(tmp_path, "runtime-test.sh", "aarch64-trixie", "meshtastic-web", "x86_64", "trixie")
    assert (r.returncode, r.stderr.strip().splitlines()[-1]) == (
        4, "FAIL: target aarch64-trixie needs a aarch64 container, this one is x86_64")
    assert _archive(root) == (None, False)


def test_a_pc_build_leaves_out_the_packages_lhpc_names_pi_only(tmp_path):
    """build.sh's declared-deps step, as it runs it, against a stand-in lhpc: the same manifest, per target."""
    import re
    m = re.search(r'pkgs="\$\("\$PY" - "\$stack" "\$TARGET" <<\'PY\'\n(.*?)\nPY\n',
                  (ROOT / "builders" / "build.sh").read_text(), re.S)
    assert m, "build.sh's declared-deps heredoc moved"
    for lhpc, with_table in ((tmp_path / "new", True), (tmp_path / "old", False)):
        core = lhpc / "lhpc" / "core"
        core.mkdir(parents=True)
        (lhpc / "lhpc" / "__init__.py").write_text("")
        (core / "__init__.py").write_text("")
        if with_table:
            (core / "platforms.py").write_text('PI_ONLY_PACKAGES = ("liblgpio-dev",)\n')
        (core / "manifest.py").write_text(
            "from types import SimpleNamespace as N\n"
            "def load_manifest():\n"
            "    reqs = [N(install='sudo apt install -y cmake'), N(install='sudo apt install -y liblgpio-dev'),\n"
            "            N(install='sudo usermod -aG spi $USER')]\n"
            "    return [N(id='daemon', components=[N(requires=reqs)])]\n")
    def run(target, lhpc="new"):
        return subprocess.run(["python3", "-", "daemon", target], input=m.group(1), capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], "PYTHONPATH": str(tmp_path / lhpc)}, timeout=30)
    def pkgs(target, lhpc="new"):
        r = run(target, lhpc)
        assert r.returncode == 0, r.stderr
        return r.stdout.split()
    assert pkgs("aarch64-trixie") == ["cmake", "liblgpio-dev"]
    assert pkgs("amd64-trixie") == pkgs("amd64-resolute") == ["cmake"]
    # An lhpc_ref from before the platform table: the Pi builds as before, a PC fails on one line.
    assert pkgs("aarch64-trixie", "old") == ["cmake", "liblgpio-dev"]
    r = run("amd64-trixie", "old")
    assert r.returncode == 4 and r.stdout == "" and r.stderr == (
        "FAIL: target amd64-trixie needs an lhpc_ref with lhpc/core/platforms.py (the Pi-only package table)\n")

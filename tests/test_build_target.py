"""builders/target.sh: the build target names its CPU and userland, the container is checked against both, and
only the Pi target gets the Raspberry Pi archive (a PC's runtime test must not find a library only that archive has)."""
import os
import subprocess
from pathlib import Path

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


def test_a_pc_target_adds_no_package_archive(tmp_path):
    for target in ("amd64-trixie", "amd64-resolute"):
        r = _sh(tmp_path, target, "target_apt_sources")
        assert r.returncode == 0 and r.stdout.strip() == f"no Raspberry Pi archive for {target}", r.stderr


def test_the_raspberry_pi_archive_is_added_through_the_target_only():
    """build.sh and runtime-test.sh both reach the archive through target_apt_sources, never on their own."""
    owners = sorted(p.name for p in (ROOT / "builders").glob("*.sh") if "sources.list.d/raspi.list" in p.read_text())
    assert owners == ["target.sh"]
    for name in ("build.sh", "runtime-test.sh"):
        text = (ROOT / "builders" / name).read_text()
        assert "source /builders/target.sh" in text and "target_check" in text and "target_apt_sources" in text


def test_a_pc_build_leaves_out_the_packages_lhpc_names_pi_only(tmp_path):
    """build.sh's declared-deps step, as it runs it, against a stand-in lhpc: the same manifest, per target."""
    import re
    m = re.search(r'pkgs="\$\("\$PY" - "\$stack" "\$TARGET" <<\'PY\'\n(.*?)\nPY\n',
                  (ROOT / "builders" / "build.sh").read_text(), re.S)
    assert m, "build.sh's declared-deps heredoc moved"
    core = tmp_path / "lhpc" / "core"
    core.mkdir(parents=True)
    (tmp_path / "lhpc" / "__init__.py").write_text("")
    (core / "__init__.py").write_text("")
    (core / "platforms.py").write_text('PI_ONLY_PACKAGES = ("liblgpio-dev",)\n')
    (core / "manifest.py").write_text(
        "from types import SimpleNamespace as N\n"
        "def load_manifest():\n"
        "    reqs = [N(install='sudo apt install -y cmake'), N(install='sudo apt install -y liblgpio-dev'),\n"
        "            N(install='sudo usermod -aG spi $USER')]\n"
        "    return [N(id='daemon', components=[N(requires=reqs)])]\n")
    def pkgs(target):
        r = subprocess.run(["python3", "-", "daemon", target], input=m.group(1), capture_output=True, text=True,
                           env={"PATH": os.environ["PATH"], "PYTHONPATH": str(tmp_path)}, timeout=30)
        assert r.returncode == 0, r.stderr
        return r.stdout.split()
    assert pkgs("aarch64-trixie") == ["cmake", "liblgpio-dev"]
    assert pkgs("amd64-trixie") == pkgs("amd64-resolute") == ["cmake"]

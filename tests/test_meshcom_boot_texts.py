"""The MeshCom package's two boot checks (`smoke.sh meshcom` and `source-check.sh`) wait for a line of the firmware's
UART log. Both ask one function, `meshcom_booted` in builders/meshcom-boot.sh, which takes the lines of
v4.41a.12.20.P-10 and the structured log lines of v4.41a.12.24."""
from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
from pathlib import Path

import pytest

BUILDERS = Path(__file__).resolve().parents[1] / "builders"
TEXTS = BUILDERS / "meshcom-boot.sh"


def _booted(log: Path) -> bool:
    """The scripts' own call: the shared file sourced, its function asked about the log."""
    r = subprocess.run(["bash", "-c", 'set -euo pipefail; source "$1" || exit 2; meshcom_booted "$2"', "-",
                        str(TEXTS), str(log)], capture_output=True, text=True)
    assert r.returncode in (0, 1), r.stderr          # 1 = no such line; anything else is a broken expression or file
    return r.returncode == 0


@pytest.mark.parametrize("line", [
    "CLIENT STARTED",                                              # v4.41a.12.20.P-10
    "[CON ]...Console started on port 2323",
    "~1 4.870 9 I sys.ready what=client",                          # v4.41a.12.24
    "~1 5.211 12 I io.console what=start port=2323",
])
def test_each_boot_line_of_an_old_and_a_new_firmware_counts_as_booted(tmp_path, line):
    log = tmp_path / "uart.log"
    log.write_text(f"rst:0x1 (POWERON_RESET),boot:0x12\n{line}\n")
    assert _booted(log)


@pytest.mark.parametrize("line", ["~1 0.412 3 I sys.boot what=start", "sysXready what=client",
                                  "ioXconsole what=start port=2323", "~1 4.870 9 I sys.ready has_ip=1",
                                  "~1 5.211 12 I io.console what=start port=9999"])
def test_a_log_without_a_boot_line_is_not_booted(tmp_path, line):
    log = tmp_path / "uart.log"
    log.write_text(f"rst:0x1 (POWERON_RESET),boot:0x12\n{line}\n")
    assert not _booted(log)


def test_both_boot_checks_ask_the_one_function_and_no_script_holds_its_own_lines():
    for name in ("smoke.sh", "source-check.sh"):
        text = (BUILDERS / name).read_text()
        assert 'source "$(dirname "${BASH_SOURCE[0]}")/meshcom-boot.sh"' in text and 'meshcom_booted "$' in text, name
    for script in sorted(BUILDERS.glob("*.sh")):
        if script != TEXTS:
            own = re.search(r"CLIENT STARTED|Console started|sys\\?\.ready|io\\?\.console|MESHCOM_BOOT_RE",
                            script.read_text())
            assert own is None, f"{script.name}: {own}"


def _meshcom_smoke(tmp_path: Path, run_sh: str) -> subprocess.CompletedProcess:
    """`bash builders/smoke.sh meshcom <root>` from the repo's folder, on a stand-in emulator: `run_sh` is the body of
    its run.sh, and an earlier run left a log with a boot line behind. The stand-in tree has no bridge, so a smoke that
    passes the MeshCom part ends there. `curl` is a stand-in on PATH that answers with a page, so no port is asked.
    The smoke has to call the emulator's stop.sh itself; what it leaves running ends with its process group."""
    emulator = tmp_path / "root" / "src" / "meshcom-qemu-raspi"
    qemu = tmp_path / "root" / "build" / "tool-cache" / "qemu-xtensa" / "x" / "qemu" / "bin" / "qemu-system-xtensa"
    curl = tmp_path / "bin" / "curl"
    for script, body in ((emulator / "scripts" / "run.sh", run_sh),
                         (emulator / "scripts" / "stop.sh",
                          "touch .run/stopped\n[ ! -f .run/pid ] || kill $(cat .run/pid)\n"), (qemu, ""),
                         (curl, 'while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done\n'
                                'echo "<html>meshcom</html>" > "$out"; printf 200\n')):
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)
    (emulator / ".run").mkdir()
    (emulator / ".run" / "uart-old.log").write_text("~1 4.870 9 I sys.ready what=client\n")
    (emulator / ".run" / "uart-latest.log").symlink_to("uart-old.log")
    with subprocess.Popen(["bash", "builders/smoke.sh", "meshcom", str(tmp_path / "root")], cwd=BUILDERS.parent,
                          env={**os.environ, "PATH": f"{curl.parent}{os.pathsep}{os.environ['PATH']}"},
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True) as smoke:
        try:
            out, err = smoke.communicate(timeout=120)
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(smoke.pid, signal.SIGKILL)
    assert (emulator / ".run" / "stopped").exists(), out + err
    return subprocess.CompletedProcess(smoke.args, smoke.returncode, out, err)


def test_the_meshcom_smoke_called_by_a_relative_path_finds_the_boot_lines(tmp_path):
    r = _meshcom_smoke(tmp_path, 'echo $$ > .run/pid\necho "~1 4.870 9 I sys.ready what=client" > .run/uart-new.log\n'
                                 'ln -sf uart-new.log .run/uart-latest.log\nexec sleep 60\n')
    assert "SMOKE: PASS (meshcom boots" in r.stdout, r.stdout + r.stderr
    assert r.returncode == 7 and "bridge not at" in r.stderr, r.stdout + r.stderr


def test_the_log_of_an_earlier_run_does_not_count_as_a_boot(tmp_path):
    r = _meshcom_smoke(tmp_path, "exit 1\n")
    assert r.returncode == 7 and "firmware did not reach the boot marker" in r.stderr, r.stdout + r.stderr

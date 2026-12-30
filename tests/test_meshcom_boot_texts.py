"""The MeshCom package's two boot checks (`smoke.sh meshcom` and `source-check.sh`) wait for a line of the firmware's
UART log. Both read one expression, builders/meshcom-boot.sh, which takes the lines of v4.41a.12.20.P-10 and the
structured log lines of v4.41a.12.24."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

BUILDERS = Path(__file__).resolve().parents[1] / "builders"
TEXTS = BUILDERS / "meshcom-boot.sh"


def _booted(log: Path) -> bool:
    """The scripts' own call: the shared file sourced, `grep -qE` on the log."""
    r = subprocess.run(["bash", "-c", 'set -euo pipefail; source "$1"; grep -qE "$MESHCOM_BOOT_RE" "$2"', "-",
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


def test_a_log_without_a_boot_line_is_not_booted(tmp_path):
    log = tmp_path / "uart.log"
    log.write_text("rst:0x1 (POWERON_RESET),boot:0x12\n~1 0.412 3 I sys.boot what=start\nsysXready what=client\n")
    assert not _booted(log)


def test_both_boot_checks_read_the_one_expression_and_no_script_holds_its_own():
    for name in ("smoke.sh", "source-check.sh"):
        text = (BUILDERS / name).read_text()
        assert 'source "$(dirname "${BASH_SOURCE[0]}")/meshcom-boot.sh"' in text and "$MESHCOM_BOOT_RE" in text, name
    for script in sorted(BUILDERS.glob("*.sh")):
        if script != TEXTS:
            text = script.read_text()
            assert "CLIENT STARTED" not in text and "Console started" not in text and "sys.ready" not in text, script.name


def test_the_meshcom_smoke_called_by_a_relative_path_finds_the_boot_lines(tmp_path):
    """`bash builders/smoke.sh meshcom <root>` from the repo's folder, on a stand-in emulator whose UART log holds a boot
    line: the MeshCom part passes. The stand-in tree has no bridge, so the smoke ends there. `curl` is a stand-in on
    PATH that answers with a page, so no port is asked."""
    emulator = tmp_path / "root" / "src" / "meshcom-qemu-raspi"
    qemu = tmp_path / "root" / "build" / "tool-cache" / "qemu-xtensa" / "x" / "qemu" / "bin" / "qemu-system-xtensa"
    curl = tmp_path / "bin" / "curl"
    for script, body in ((emulator / "scripts" / "run.sh", ""), (emulator / "scripts" / "stop.sh", ""), (qemu, ""),
                         (curl, 'while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done\n'
                                'echo "<html>meshcom</html>" > "$out"; printf 200\n')):
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)
    (emulator / ".run").mkdir()
    (emulator / ".run" / "uart-latest.log").write_text("~1 4.870 9 I sys.ready what=client\n")
    r = subprocess.run(["bash", "builders/smoke.sh", "meshcom", str(tmp_path / "root")], cwd=BUILDERS.parent,
                       env={**os.environ, "PATH": f"{curl.parent}{os.pathsep}{os.environ['PATH']}"},
                       capture_output=True, text=True, timeout=120)
    assert "SMOKE: PASS (meshcom boots" in r.stdout, r.stdout + r.stderr
    assert r.returncode == 7 and "bridge not at" in r.stderr, r.stdout + r.stderr

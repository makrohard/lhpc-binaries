"""The MeshCom package's two boot checks (`smoke.sh meshcom` and `source-check.sh`) wait for a line of the firmware's
UART log. Both read one expression, builders/meshcom-boot.sh, which takes the lines of a firmware up to v4.41a.12.20
and those of one with the structured log lines."""
from __future__ import annotations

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
    "CLIENT STARTED",                                              # up to v4.41a.12.20
    "[CON ]...Console started on port 2323",
    "~1 4.870 9 I sys.ready what=client",                          # the structured log lines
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

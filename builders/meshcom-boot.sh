# Sourced by smoke.sh and source-check.sh: `meshcom_booted <uart log>` is true when the log holds a line that says the
# MeshCom firmware has booted. The first two are lines of v4.41a.12.20.P-10, the last two the structured log lines of
# v4.41a.12.24.
MESHCOM_BOOT_RE='CLIENT STARTED|Console started on port 2323|sys\.ready what=client|io\.console what=start port=2323'
meshcom_booted() { grep -qE "$MESHCOM_BOOT_RE" "$1"; }

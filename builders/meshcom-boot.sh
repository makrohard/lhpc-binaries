# Sourced by smoke.sh and source-check.sh: the UART lines that say a MeshCom firmware has booted, as one `grep -E`
# expression. The first two are the lines of v4.41a.12.20.P-10, the last two the structured log lines of v4.41a.12.24.
MESHCOM_BOOT_RE='CLIENT STARTED|Console started on port 2323|sys\.ready what=client|io\.console what=start port=2323'

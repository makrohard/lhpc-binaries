# Sourced by smoke.sh and source-check.sh: the UART lines that say a MeshCom firmware has booted, as one `grep -E`
# expression. A firmware up to v4.41a.12.20 writes the first two, one with the structured log lines the last two.
MESHCOM_BOOT_RE='CLIENT STARTED|Console started on port 2323|sys\.ready what=client|io\.console what=start port=2323'

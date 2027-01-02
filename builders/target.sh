# Sourced by build.sh and runtime-test.sh: the build TARGET (a dispatch input) and the userland it means.
#   aarch64-trixie  a Raspberry Pi: Debian Trixie + the Raspberry Pi archive (RPi-only packages such as liblgpio)
#   amd64-trixie    a PC on Debian 13: Debian only
#   amd64-resolute  a PC on Ubuntu 26.04: Ubuntu only
# FS_ROOT (test seam, default ""): prefixes only where this file is sourced from, runtime-test.sh's fragment and the
#   RPi key + sources line; every other step reads /out and /builders as the container mounts them.
# The container must BE that userland (CPU and codename checked here), so an artifact is never labelled with a
# target it was not built and tested on. A PC gets no RPi archive: a runtime library only that archive has must
# fail the runtime test, not pass it.
TARGET="${TARGET:-aarch64-trixie}"
case "$TARGET" in
  aarch64-trixie|amd64-trixie|amd64-resolute) ;;
  *) echo "FAIL: unknown target '$TARGET' (aarch64-trixie, amd64-trixie, amd64-resolute)" >&2; exit 4 ;;
esac
TARGET_ARCH="${TARGET%%-*}"
TARGET_OS="${TARGET#*-}"
export TARGET TARGET_ARCH TARGET_OS

target_check() {
  local machine codename
  machine="$(uname -m)"
  codename="$(sed -n 's/^VERSION_CODENAME=//p' "${OS_RELEASE:-/etc/os-release}" | tr -d '"')"  # OS_RELEASE: test seam
  case "$TARGET_ARCH:$machine" in
    aarch64:aarch64|amd64:x86_64) ;;
    *) echo "FAIL: target $TARGET needs a ${TARGET_ARCH} container, this one is $machine" >&2; exit 4 ;;
  esac
  [ "$codename" = "$TARGET_OS" ] \
    || { echo "FAIL: target $TARGET needs a $TARGET_OS userland, this one is '${codename:-unknown}'" >&2; exit 4; }
  echo "target: $TARGET ($machine, $codename)"
}

# Prints the digest-pinned image of this target's userland (containers.env). The workflow's jobs start their
# container with it; anything but one pin for the codename is a failure, never a default.
target_container() {
  local line
  line="$(sed -n "/^${TARGET_OS}=/p" "${BASH_SOURCE[0]%/*}/containers.env")"
  [[ "$line" =~ ^${TARGET_OS}=[a-z]+@sha256:[0-9a-f]{64}$ ]] \
    || { echo "FAIL: containers.env has no single digest-pinned image for $TARGET_OS" >&2; return 4; }
  echo "${line#*=}"
}

# The stacks a target builds: every target builds every stack, except the Meshtastic web client. It is a browser client
# with no machine code, so it is built once, on the Pi target, and a PC installs that same build.
target_stack_check() {
  case "$1" in
    meshtastic-web) [ "$TARGET" = aarch64-trixie ] \
      || { echo "FAIL: $1 is built for aarch64-trixie only (target $TARGET)" >&2; exit 4; } ;;
  esac
}

# The Raspberry Pi archive, for the Pi target only. Its signing key is vendored in this repo (the authentic
# 'Raspberry Pi Archive Signing Key', fingerprint CF8A1AF5...7FA3303E), so no trust is added and no key is fetched.
target_apt_sources() {
  [ "$TARGET" = aarch64-trixie ] || { echo "no Raspberry Pi archive for $TARGET"; return 0; }
  install -D -m 0644 "${FS_ROOT:-}/keyrings/raspberrypi-archive.asc" \
    "${FS_ROOT:-}/usr/share/keyrings/raspberrypi-archive.asc"
  echo "deb [signed-by=/usr/share/keyrings/raspberrypi-archive.asc] http://archive.raspberrypi.com/debian trixie main" \
    > "${FS_ROOT:-}/etc/apt/sources.list.d/raspi.list"
  apt-get update -qq
}

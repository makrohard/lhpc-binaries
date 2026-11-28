#!/usr/bin/env bash
# THE single headless-policy validator (was three per-builder copies of one regex).
#
#   headless_deps_check  <name> <pkg>...   — fail if any RUNTIME PACKAGE is graphics/audio
#   ldd_closure_check    <name> <elf>...   — fail if any ELF has an unresolved "not found" dep
#
# Sourced by the stack builders (build stage) AND runtime-test.sh (clean-runtime stage), so the
# policy can never drift between the two.

# Mirrors loraham-pi-control lhpc/core/deps.py `_DENY_RE` (the authoritative headless installation
# guard) plus Qt and PipeWire; keep in sync with it. Matched case-insensitively against package
# NAMES (unanchored, so a variant like libgl1-mesa-glx is caught too).
_HEADLESS_DENY='libgtk-|libgdk-|python3-tk|tk[0-9]|libsdl|libx11|libxcb|libxext|libxrandr|libxcursor|libxi[0-9]|libxfixes|libxss|xserver-|xwayland|x11-common|xauth|libwayland-|wayland|libgbm|libdrm|libegl|libgl[0-9x]|mesa-|libllvm|libpulse|libasound|libinput|libxkbcommon|adwaita-|gnome-|kde-|xfce4|lxde|cups|fonts-|libqt|qt[0-9]|qtbase|pipewire|libpipewire|libspa-'

headless_deps_check() {
  local name="$1"; shift
  if printf '%s\n' "$@" | grep -qiE "$_HEADLESS_DENY"; then
    echo "FAIL(${name}): graphics/audio runtime dependency detected — headless policy" >&2
    printf '%s\n' "$@" | grep -iE "$_HEADLESS_DENY" >&2
    return 6
  fi
  return 0
}

ldd_closure_check() {
  local name="$1"; shift
  local bad=0 elf out
  for elf in "$@"; do
    # Static or non-dynamic ELFs report "not a dynamic executable" — that is fine.
    out="$(ldd "$elf" 2>&1 || true)"
    if grep -q "not found" <<<"$out"; then
      echo "FAIL(${name}): unresolved shared-library dependency in ${elf}:" >&2
      grep "not found" <<<"$out" >&2
      bad=1
    fi
  done
  return $bad
}

# The daemon's Meshstick library is dlopen()ed at run time, not linked, so ldd of the binary never
# loads it: load each one under `root` the way the daemon does (RTLD_NOW, every symbol bound).
dlopen_check() {  # dlopen_check <root>
  local so
  while IFS= read -r so; do
    python3 -c 'import ctypes, os, sys; ctypes.CDLL(sys.argv[1], mode=os.RTLD_NOW)' "$so" \
      || { echo "FAIL: $so does not load" >&2; exit 9; }
    echo "dlopen: ${so#"$1"/} loads"
  done < <(find "$1" -type f -path '*/loraham_daemon/lib/libloraham-ch341.so')
}

# The Pi's daemon drives the SPI boards through lgpio. Where the build found no <lgpio.h>, the daemon's build.sh
# makes a daemon for the USB sticks only, which refuses every Pi board at start: such an aarch64-trixie daemon must
# never publish. ldd (the clean image has no binutils): the binary resolves liblgpio.so.1 only when it links it.
pi_daemon_lgpio_check() {  # pi_daemon_lgpio_check <stack> <target> <root>
  [ "$1" = daemon ] && [ "$2" = aarch64-trixie ] || return 0
  local bin out
  bin="$(find "$3" -type f -path '*/loraham_daemon/loraham_daemon' | head -1)"
  [ -n "$bin" ] || { echo "FAIL: no loraham_daemon in the daemon artifact" >&2; exit 3; }
  out="$(ldd "$bin" 2>/dev/null || true)"
  grep -qE '^[[:space:]]*liblgpio\.so\.1 => /' <<<"$out" \
    || { echo "FAIL: the Pi daemon was built without lgpio (it does not link liblgpio.so.1)" >&2; exit 3; }
  echo "lgpio: the Pi daemon links liblgpio.so.1"
}

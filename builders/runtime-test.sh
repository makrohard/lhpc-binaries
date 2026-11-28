#!/usr/bin/env bash
# CLEAN-RUNTIME test stage (A6). Runs in a FRESH digest-pinned container of the TARGET WITHOUT any
# build toolchain. Proves the artifact runs with ONLY the declared runtime_deps installed —
# the build container is full of compilers and -dev packages and proves nothing about a Pi.
#
# Inputs (read-only): /out (tarball + fragment from the build job), /builders, /keyrings.
set -euo pipefail

STACK="${STACK:?}"
FRAG="${FS_ROOT:-}/out/${STACK}.frag.json"
[ -f "$FRAG" ] || { echo "FAIL: fragment $FRAG missing" >&2; exit 2; }
# Bind the fragment's internal stack to the trusted dispatched $STACK (audit: this job used $STACK
# for the path but then read the fragment's own fields — a mismatched stack must fail here).
FSTACK="$(sed -n 's/.*"stack"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$FRAG" | head -1)"
[ "$FSTACK" = "$STACK" ] || { echo "FAIL: fragment stack '$FSTACK' != dispatched '$STACK'" >&2; exit 2; }

echo "==> Harness tooling (test mechanics only — NOT the artifact's runtime deps)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends \
  ca-certificates curl git zstd tar python3 file procps >/dev/null

echo "==> Target userland (runtime_deps may include RPi-specific packages on the Pi target only)"
source "${FS_ROOT:-}/builders/target.sh"
target_check
FTARGET="$(sed -n 's/.*"target"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$FRAG" | head -1)"
[ "$FTARGET" = "$TARGET" ] || { echo "FAIL: fragment target '$FTARGET' != dispatched '$TARGET'" >&2; exit 2; }
# A PC has no RPi archive: a runtime library only that archive ships must fail here, as it would on the PC.
target_apt_sources

if [ "$STACK" = "meshtastic-web" ]; then
  # A browser client, no ELF: its gate is the lab smoke against the meshtasticd it pairs with.
  if [ "${SMOKE_TEST:-true}" = "false" ]; then
    echo "RUNTIME-TEST: smoke skipped (diagnostic build)"; exit 0
  fi
  exec bash /builders/web-smoke.sh
fi

read_frag() { python3 -c "import json,sys; d=json.load(open('$FRAG')); print(d$1)"; }
FNAME="$(read_frag "['filename']")"
SHA="$(read_frag "['sha256']")"
DEPS="$(python3 -c "import json; print(' '.join(json.load(open('$FRAG'))['runtime_deps']))")"
echo "artifact: $FNAME"
echo "declared runtime_deps: ${DEPS:-<none>}"

echo "==> Install ONLY the declared runtime_deps (+ audit the FULL installed delta)"
source /builders/headless-policy.sh
pkgset() { dpkg-query -W -f='${Package}\n' 2>/dev/null | sort -u; }
before="$(pkgset)"
[ -z "$DEPS" ] || apt-get install -y --no-install-recommends $DEPS >/dev/null
mapfile -t DELTA < <(comm -13 <(printf '%s\n' "$before") <(pkgset))
echo "packages added by runtime_deps: ${DELTA[*]:-<none>}"
# The COMPLETE delta (runtime_deps + everything they transitively pulled) — not just the ldd-named
# packages — must contain no GUI/audio and no compiler/development package. A runtime dep must never
# drag a graphical, audio or build stack onto a Pi (audit: the name-only ldd scan missed packages
# pulled transitively, or added by a tampered runtime_deps list).
headless_deps_check "runtime-delta" "${DELTA[@]:-}" || exit 6
_DEVRE='(-dev|-dbg)$|^(gcc|g\+\+|clang|cpp|make|cmake|ninja-build|binutils|pkg-config|autoconf|automake|libtool|libc6-dev|linux-libc-dev|build-essential)([:.+-]|$)'
if printf '%s\n' "${DELTA[@]:-}" | grep -qE -- "$_DEVRE"; then
  echo "FAIL: runtime install pulled a compiler/development package:" >&2
  printf '%s\n' "${DELTA[@]:-}" | grep -E -- "$_DEVRE" >&2
  exit 9
fi
echo "installed-delta policy: clean (no GUI/audio, no compiler/dev)"

echo "==> Verify + extract into a clean runtime root"
ROOT=/rt/root
mkdir -p "$ROOT"
echo "$SHA  /out/$FNAME" | sha256sum -c - >/dev/null || { echo "FAIL: tarball sha256 mismatch" >&2; exit 3; }
if [ "$STACK" = "meshcom" ]; then
  # The meshcom artifact overlays a PINNED clone (run scripts live in the repo) — recreate
  # exactly what lhpc's binary channel will do on the Pi: clone at the recorded component
  # commit FIRST, then extract the overlay on top.
  QCOMMIT="$(read_frag "['components']['meshcom-qemu']")"
  git clone --quiet https://github.com/makrohard/meshcom-qemu-raspi.git "$ROOT/src/meshcom-qemu-raspi"
  git -C "$ROOT/src/meshcom-qemu-raspi" fetch --quiet origin "$QCOMMIT" 2>/dev/null || true
  git -C "$ROOT/src/meshcom-qemu-raspi" -c advice.detachedHead=false checkout --quiet "$QCOMMIT"
fi
tar --zstd -C "$ROOT" -xf "/out/$FNAME"

echo "==> ELF dependency closure on the CLEAN image"
source /builders/headless-policy.sh
mapfile -t ELFS < <(find "$ROOT" -type f -exec sh -c 'file -b "$1" | grep -q "^ELF" && echo "$1"' _ {} \;)
echo "ELF binaries in artifact: ${#ELFS[@]}"
[ "${#ELFS[@]}" -gt 0 ] || { echo "FAIL: no ELF binaries found in artifact" >&2; exit 3; }
ldd_closure_check "$STACK-clean" "${ELFS[@]}"

echo "==> Every resolved library must come from runtime_deps or the documented base image"
# The harness itself installs curl/git/python3/file/procps and their libraries. Without this
# check a MISSING declared dependency can be silently satisfied by a harness package, and the
# artifact then fails on a real Pi that installed only runtime_deps (audit finding).
BASE_ALLOW="libc6 libgcc-s1 libstdc++6 zlib1g libzstd1 liblzma5 libbz2-1.0 libselinux1 libpcre2-8-0"
bad=0
for elf in "${ELFS[@]}"; do
  while read -r so; do
    [ -n "$so" ] || continue
    pkg="$(dpkg -S "$(readlink -f "$so" 2>/dev/null || echo "$so")" 2>/dev/null | cut -d: -f1 | head -1)"
    [ -n "$pkg" ] || { echo "FAIL: $so is owned by no package" >&2; bad=1; continue; }
    case " $DEPS $BASE_ALLOW " in
      *" $pkg "*) ;;
      *) echo "FAIL: $elf needs $pkg (via $so), which is NOT in runtime_deps — it was only" >&2
         echo "      present because the TEST HARNESS installed it." >&2; bad=1 ;;
    esac
  done < <(ldd "$elf" 2>/dev/null | grep -oE '/[^ ]+\.so[.0-9]*' | sort -u)
done
[ "$bad" -eq 0 ] || exit 9
echo "runtime_deps closure: complete"

# A dlopen()ed library (the daemon's Meshstick lib/) must load with only runtime_deps installed.
dlopen_check "$ROOT"
pi_daemon_lgpio_check "$STACK" "$TARGET" "$ROOT"

if [ "${SMOKE_TEST:-true}" = "false" ]; then
  echo "RUNTIME-TEST: extraction + ELF closure OK; smoke skipped (diagnostic build)"
  exit 0
fi

echo "==> The SAME smoke test, on the clean image"
bash /builders/smoke.sh "$STACK" "$ROOT"
echo "RUNTIME-TEST: PASS (clean image + declared runtime_deps only)"

#!/usr/bin/env bash
# THE per-stack smoke tests, callable from BOTH stages so they can never drift:
#   * build stage      — proves the freshly built artifacts run at all;
#   * runtime-test     — proves them again on a CLEAN image with ONLY runtime_deps installed.
#
#   smoke.sh <stack> <runtime-root>
#
# Exit codes: 7 = boot/exec failure, 8 = web server or GUI unreachable. Prints "SMOKE: PASS ..." on success.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/meshcom-boot.sh"

STACK="${1:?stack}"
ROOT="${2:?runtime root}"

smoke_daemon() {
  local bin="$ROOT/src/loraham-daemon/loraham_daemon/loraham_daemon" out
  [ -x "$bin" ] || { echo "FAIL: daemon binary not at $bin" >&2; exit 7; }
  # `--version` proves the dynamic loader resolves every .so AT RUNTIME and main() runs —
  # no radio hardware needed. The daemon is a Unix-socket service; there is no web check.
  if ! out="$("$bin" --version 2>&1)"; then
    echo "FAIL: daemon --version did not exit 0" >&2
    # A missing library is an environment/packaging problem, not a build bug.
    grep -iE "error while loading shared|cannot open shared object" <<<"$out" >&2 || echo "$out" >&2
    exit 7
  fi
  echo "$out"
  grep -q 'loraham_daemon' <<<"$out" || { echo "FAIL: unexpected --version output" >&2; exit 7; }
  echo "SMOKE: PASS (daemon executes on target userland)"
}

smoke_meshtastic() {
  local mtd="$ROOT/build/tools/meshtasticd/meshtasticd"
  [ -x "$mtd" ] || { echo "FAIL: meshtasticd not at $mtd" >&2; exit 7; }
  "$mtd" --version 2>&1 | sed -n '1p' || true
  local sm; sm="$(mktemp -d)"
  # meshtasticd's own ports. Only its tests move them (to free ports, never a real stack's).
  local web_port="${SMOKE_WEB_PORT:-9443}" api_port="${SMOKE_API_PORT:-4403}"
  # Only what meshtasticd itself owns: it boots, its web server answers, its API port accepts.
  # The web client is its own artifact (meshtastic-web) with its own smoke, so the root here is
  # an empty directory and any HTTP status (an empty root gives 404) proves the server runs.
  # `Lora: Module: sim` = SimRadio (no SPI/GPIO); explicit MAC because the container has no
  # usable interface (else exit 8 "Please set a MAC Address"). Self-generated SSL cert.
  mkdir -p "$sm/web"
  cat > "$sm/config.yaml" <<YAML
---
Lora:
  Module: sim
Webserver:
  Port: $web_port
  RootPath: $sm/web
  SSLKey: $sm/key.pem
  SSLCert: $sm/cert.pem
Logging:
  LogLevel: info
General:
  MACAddress: "02:00:00:00:00:01"
YAML
  HOME="$sm" "$mtd" -c "$sm/config.yaml" >"$sm/meshtasticd.log" 2>&1 &
  local mpid=$! web=0 api=0 code
  echo "meshtasticd pid $mpid — polling https://127.0.0.1:$web_port/ and TCP $api_port"
  for _ in $(seq 1 40); do
    if ! kill -0 "$mpid" 2>/dev/null; then echo "meshtasticd exited early"; break; fi
    code="$(curl -k -s -o /dev/null -w '%{http_code}' --max-time 3 "https://127.0.0.1:$web_port/" 2>/dev/null || true)"
    if [ -n "$code" ] && [ "$code" != "000" ]; then web=1; echo "web server HTTP $code"; break; fi
    sleep 2
  done
  if [ "$web" = "1" ]; then
    for _ in 1 2 3 4 5; do
      if (exec 3<>"/dev/tcp/127.0.0.1/$api_port") 2>/dev/null; then api=1; echo "API port $api_port accepts"; break; fi
      sleep 1
    done
  fi
  local alive=0; kill -0 "$mpid" 2>/dev/null && alive=1
  kill -TERM "$mpid" 2>/dev/null || true; sleep 1; kill -KILL "$mpid" 2>/dev/null || true
  if [ "$web" != "1" ] || [ "$api" != "1" ] || [ "$alive" != "1" ]; then
    echo "=== meshtasticd log (tail) ==="; tail -50 "$sm/meshtasticd.log" 2>/dev/null || true
    [ "$alive" = "1" ] || { echo "FAIL: meshtasticd exited (boot failure)" >&2; exit 7; }
    [ "$web" = "1" ] || { echo "FAIL: meshtasticd web server not answering on :$web_port" >&2; exit 8; }
    echo "FAIL: meshtasticd API port $api_port not accepting" >&2; exit 7
  fi
  echo "SMOKE: PASS (meshtasticd boots as sim node; web server answers on :$web_port; API on $api_port)"
}

smoke_meshcom() {
  # Boots the firmware under the packaged qemu via the repo's own run.sh. The meshcom-qemu
  # CLONE must exist in the root (build stage: cloned by the builder; runtime stage:
  # runtime-test.sh clones it at the recorded component commit — exactly what lhpc will do).
  local qpath
  qpath="$(ls -d "$ROOT"/src/meshcom-qemu-raspi 2>/dev/null | head -1)"
  [ -n "$qpath" ] || { echo "FAIL: meshcom-qemu clone missing under $ROOT/src" >&2; exit 7; }
  local qemu_bin
  qemu_bin="$(ls "$ROOT"/build/tool-cache/qemu-xtensa/*/qemu/bin/qemu-system-xtensa 2>/dev/null | head -1)"
  [ -x "$qemu_bin" ] || { echo "FAIL: packaged qemu-system-xtensa missing" >&2; exit 7; }
  "$qemu_bin" --version 2>&1 | head -1 || true
  (
    cd "$qpath"
    mkdir -p .run
    rm -f .run/uart-latest.log   # the link of an earlier run: its log would count as this boot
    scripts/run.sh --qemu "$qemu_bin" --env qemu-headless-extradio-gpsd >.run/smoke-run.log 2>&1 &
    RUNPID=$!
    booted=0
    for _ in $(seq 1 150); do
      UART="$(readlink -f .run/uart-latest.log 2>/dev/null || true)"
      if [ -n "$UART" ] && [ -f "$UART" ] && meshcom_booted "$UART"; then booted=1; break; fi
      if ! kill -0 "$RUNPID" 2>/dev/null; then echo "run.sh exited early"; break; fi
      sleep 4
    done
    if [ "$booted" != "1" ]; then
      echo "=== UART tail ==="; tail -60 "${UART:-/dev/null}" 2>/dev/null || true
      echo "=== run log ==="; tail -20 .run/smoke-run.log 2>/dev/null || true
      scripts/stop.sh >/dev/null 2>&1 || true
      echo "FAIL: firmware did not reach the boot marker" >&2; exit 7
    fi
    echo "SMOKE: boot marker seen"
    web=0
    for _ in $(seq 1 30); do
      code="$(curl -s -o .run/web.html -w '%{http_code}' --max-time 3 http://127.0.0.1:18083/ 2>/dev/null || true)"
      if [ "$code" = "200" ] && grep -qiE 'meshcom|<html|<!doctype' .run/web.html; then
        web=1; echo "web GUI 200 ($(wc -c <.run/web.html) bytes)"; break
      fi
      sleep 2
    done
    scripts/stop.sh >/dev/null 2>&1 || true
    if [ "$web" != "1" ]; then echo "FAIL: meshcom web GUI not reachable on :18083" >&2; exit 8; fi
    echo "SMOKE: PASS (meshcom boots + web GUI reachable on :18083)"
  )
  smoke_bridge
}

smoke_bridge() {
  # --- bridge: exec + startup path ---
  # `--backend fake` is the built-in bounded backend, so no real LoRaHAM daemon or MeshCom endpoint
  # is needed: the bridge must execute (dynamic link OK), then actually come up and serve TCP.
  local bridge="$ROOT/src/meshcom-loraham-bridge/build/meshcom-loraham-bridge"
  local bport="${SMOKE_BRIDGE_PORT:-7018}" help
  [ -x "$bridge" ] || { echo "FAIL: bridge not at $bridge" >&2; exit 7; }
  echo "bridge version: $("$bridge" --version 2>&1 | head -1)"
  "$bridge" --version >/dev/null 2>&1 || { echo "FAIL: bridge --version did not exit 0" >&2; exit 7; }
  # A bridge from 0.3.0 on refuses to start without its TX power ceiling (--max-power, required); an
  # older one refuses the unknown flag. Its own --help says which it is. The fake backend has no radio.
  local maxp=()
  help="$("$bridge" --help 2>&1 || true)"
  if grep -q -- '--max-power' <<<"$help"; then maxp=(--max-power 10); fi
  local blog; blog="$(mktemp)"
  "$bridge" --backend fake --bind 127.0.0.1 --port "$bport" "${maxp[@]}" >"$blog" 2>&1 &
  local bpid=$! serves=0
  # It must be genuinely serving on its TCP port — bash /dev/tcp, no extra tooling. A loaded machine may
  # need more than a moment to start it, so it is asked for up to 30 s, while the bridge runs.
  for _ in $(seq 1 60); do
    kill -0 "$bpid" 2>/dev/null || break
    if (exec 3<>/dev/tcp/127.0.0.1/"$bport") 2>/dev/null; then serves=1; break; fi
    sleep 0.5
  done
  sleep 1          # and it is still up a moment later
  if ! kill -0 "$bpid" 2>/dev/null; then
    echo "=== bridge log ==="; cat "$blog" >&2
    echo "FAIL: bridge exited during startup" >&2; exit 7
  fi
  if [ "$serves" != 1 ]; then
    kill -KILL "$bpid" 2>/dev/null || true
    echo "=== bridge log ==="; cat "$blog" >&2
    echo "FAIL: bridge not accepting TCP on :$bport" >&2; exit 8
  fi
  kill -TERM "$bpid" 2>/dev/null; sleep 1; kill -KILL "$bpid" 2>/dev/null || true
  echo "SMOKE: PASS (bridge starts with fake backend${maxp[*]:+ ${maxp[*]}} + serves TCP on :$bport)"
}

case "$STACK" in
  daemon)     smoke_daemon ;;
  meshtastic) smoke_meshtastic ;;
  meshcom)    smoke_meshcom ;;
  meshcom-bridge) smoke_bridge ;;   # the bridge part alone (tests)
  *) echo "unknown stack for smoke: $STACK" >&2; exit 2 ;;
esac

#!/usr/bin/env bash
# The Meshtastic web client for one channel (no ref input): dev = upstream `main` HEAD, built by
# upstream's own pnpm recipe under pinned Node + JDK 21; stable = the newest release, from the container
# that upstream publishes with it. Neither takes the `build.tar` that upstream packs: it lacks files that
# the client asks for (.wasm, .woff2). A 40-hex dev SOURCE_COMMIT is a diagnostic build, never published.
# The artifact holds only the client as meshtasticd serves it, under build/tools/meshtastic-web/web/.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/retry.sh"

DIST=/out
UPSTREAM=https://github.com/meshtastic/web
CHANNEL="${WEB_CHANNEL:-}"
[ "$CHANNEL" = dev ] || [ "$CHANNEL" = stable ] || { echo "FAIL: channel must be dev or stable (got '$CHANNEL')" >&2; exit 2; }
if [ -n "${SOURCE_COMMIT:-}" ]; then
  [ "$CHANNEL" = dev ] || { echo "FAIL: meshtastic-web takes a source_commit only on channel dev (stable = the newest release)" >&2; exit 2; }
  [[ "$SOURCE_COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "FAIL: source_commit must be a full 40-hex upstream commit (got '$SOURCE_COMMIT')" >&2; exit 2; }
fi

# Node for the dev build: the official linux-arm64 tarball, pinned by version and sha256 (upstream
# builds with Node 24; the Pi never runs it).
NODE_VERSION=v24.21.0
NODE_SHA256=6ad1325edbdb5649c379b75a237147a666c95d4f9ae8d340fef2d1575d289ad2
# JDK for the dev build: Eclipse Temurin 21 (full JDK), the official linux-aarch64 tarball, pinned by
# release and sha256 (upstream's sdk-kmp Gradle build needs JDK 21; build time only, the Pi never runs
# Java). Bump both from the release's .sha256.txt.
JDK_VERSION=21.0.13.1+2
JDK_SHA256=8c72816a6b308842d5ed1f13e5826b69c567da4784f7238d7e800efa71fe54b1

WORK="$(mktemp -d)"
CLIENT="$WORK/client"                                 # the built client, from either channel

latest_release() {   # upstream's newest release tag; by way of a file, so an answer that broke off is never parsed
  curl -fsSL --retry 3 --retry-all-errors -o "$WORK/latest.json" "https://api.github.com/repos/meshtastic/web/releases/latest" \
    && python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["tag_name"])' "$WORK/latest.json"
}
if [ "$CHANNEL" = dev ]; then
  if [ -n "${SOURCE_COMMIT:-}" ]; then
    WEB_COMMIT="$SOURCE_COMMIT"
    echo "==> dev: $UPSTREAM commit $WEB_COMMIT (source_commit: DIAGNOSTIC, never published)"
  else
    WEB_COMMIT="$(retry 3 git ls-remote "$UPSTREAM" refs/heads/main | cut -f1)"
    [[ "$WEB_COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "FAIL: could not resolve $UPSTREAM main" >&2; exit 4; }
    echo "==> dev: $UPSTREAM main = $WEB_COMMIT"
  fi
  git init -q "$WORK/web"
  retry 3 git -C "$WORK/web" fetch -q --depth 1 "$UPSTREAM" "$WEB_COMMIT"
  git -C "$WORK/web" -c advice.detachedHead=false checkout -q FETCH_HEAD
  [ "$(git -C "$WORK/web" rev-parse HEAD)" = "$WEB_COMMIT" ] || { echo "FAIL: checkout is not $WEB_COMMIT" >&2; exit 4; }

  echo "==> Node $NODE_VERSION (sha256-pinned)"
  curl -fsSL --retry 3 --retry-all-errors -o "$WORK/node.tar.xz" \
    "https://nodejs.org/dist/$NODE_VERSION/node-$NODE_VERSION-linux-arm64.tar.xz"
  echo "$NODE_SHA256  $WORK/node.tar.xz" | sha256sum -c - >/dev/null || { echo "FAIL: Node tarball sha256 mismatch" >&2; exit 4; }
  mkdir -p /opt/node && tar -xJf "$WORK/node.tar.xz" -C /opt/node --strip-components=1
  export PATH="/opt/node/bin:$PATH" COREPACK_ENABLE_DOWNLOAD_PROMPT=0
  corepack enable                                   # pnpm at the version upstream's packageManager names

  echo "==> JDK $JDK_VERSION (sha256-pinned)"
  curl -fsSL --retry 3 --retry-all-errors -o "$WORK/jdk.tar.gz" \
    "https://github.com/adoptium/temurin21-binaries/releases/download/jdk-${JDK_VERSION/+/%2B}/OpenJDK21U-jdk_aarch64_linux_hotspot_${JDK_VERSION/+/_}.tar.gz"
  echo "$JDK_SHA256  $WORK/jdk.tar.gz" | sha256sum -c - >/dev/null || { echo "FAIL: JDK tarball sha256 mismatch" >&2; exit 4; }
  mkdir -p /opt/jdk && tar -xzf "$WORK/jdk.tar.gz" -C /opt/jdk --strip-components=1
  export JAVA_HOME=/opt/jdk PATH="/opt/jdk/bin:$PATH"
  java -version

  echo "==> Upstream recipe"
  (cd "$WORK/web" && pnpm install --frozen-lockfile)   # no retry around it: pnpm repeats a failed fetch itself
  (cd "$WORK/web/apps/web" && pnpm run build)
  mv "$WORK/web/apps/web/dist" "$CLIENT"
  LATEST="$(latest_release)"
  [[ "$LATEST" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "FAIL: unexpected release tag '$LATEST'" >&2; exit 4; }
  WEB_VERSION="nightly-${LATEST}-${WEB_COMMIT:0:12}"   # upstream's own nightly label
else
  WEB_VERSION="$(latest_release)"
  [[ "$WEB_VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "FAIL: unexpected release tag '$WEB_VERSION'" >&2; exit 4; }
  WEB_COMMIT="$(retry 3 git ls-remote "$UPSTREAM" "refs/tags/$WEB_VERSION*" \
                | python3 -c 'import sys; sys.path.insert(0, "/builders")
from lib_web import peeled_commit
print(peeled_commit(sys.stdin.read(), sys.argv[1]) or "")' "$WEB_VERSION")"
  [ -n "$WEB_COMMIT" ] || { echo "FAIL: tag $WEB_VERSION does not resolve to a commit" >&2; exit 4; }
  echo "==> stable: $WEB_VERSION = $WEB_COMMIT"
  registry() {   # <path> <file>; the registry wants a token also from a visitor without an account, and takes any
    curl -fsSL --retry 3 --retry-all-errors -H "Authorization: Bearer QQ==" \
      -H "Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json" \
      -o "$2" "https://ghcr.io/v2/meshtastic/web/$1"
  }
  pick() {   # <lib_web function> <json file>...
    python3 -c 'import json, sys; sys.path.insert(0, "/builders")
import lib_web
print(getattr(lib_web, sys.argv[1])(*(json.load(open(f)) for f in sys.argv[2:])) or "")' "$@"
  }
  # Upstream puts the container up some minutes after the release's files.
  registry "manifests/$WEB_VERSION" "$WORK/index.json" ||
    { echo "FAIL: upstream's registry gave no container of $WEB_VERSION" >&2; exit 4; }
  registry "manifests/$(pick arm64_image "$WORK/index.json")" "$WORK/image.json"
  registry "blobs/$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["config"]["digest"])' "$WORK/image.json")" "$WORK/config.json"
  LAYER="$(pick client_layer "$WORK/image.json" "$WORK/config.json")"
  [[ "$LAYER" =~ ^[0-9a-f]{64}$ ]] || { echo "FAIL: the container of $WEB_VERSION names no single layer with the client" >&2; exit 4; }
  registry "blobs/sha256:$LAYER" "$WORK/layer.tar.gz"
  echo "$LAYER  $WORK/layer.tar.gz" | sha256sum -c - >/dev/null || { echo "FAIL: container layer sha256 mismatch" >&2; exit 4; }
  mkdir "$WORK/layer" && tar -xzf "$WORK/layer.tar.gz" -C "$WORK/layer"
  mv "$WORK/layer/usr/share/nginx/html" "$CLIENT"
  rm -rf "$CLIENT/output" "$CLIENT/build.tar"          # what upstream packs its build.tar from, and that file
fi

echo "==> Stage the served tree"
STAGE="$WORK/stage"
SERVED="$STAGE/build/tools/meshtastic-web/web"
mkdir -p "$(dirname "$SERVED")"
mv "$CLIENT" "$SERVED"
[ -f "$SERVED/index.html" ] || { echo "FAIL: the client has no index.html" >&2; exit 5; }
BUNDLE="$(python3 -c 'import sys; sys.path.insert(0, "/builders")
from lib_web import main_bundle
print(main_bundle(open(sys.argv[1]).read()) or "")' "$SERVED/index.html")"
if [ -z "$BUNDLE" ] || [ ! -s "$SERVED/$BUNDLE" ]; then
  echo "FAIL: index.html loads no main bundle present in the tree" >&2; exit 5
fi
MISSING="$(python3 -c 'import sys; sys.path.insert(0, "/builders")
from lib_web import missing_files
print(*missing_files(sys.argv[1]))' "$SERVED")"
[ -z "$MISSING" ] || { echo "FAIL: the client asks for files that it does not have: $MISSING" >&2; exit 5; }
echo "served tree: $(find "$SERVED" -type f | wc -l) files, main bundle $BUNDLE"

echo "==> Pack + fragment"
MTD_PIN="$("$PY" -c 'import sys; sys.path.insert(0, "/builders")
from lib_provenance import derive
print(derive("meshtastic")[1]["meshtastic"])')"
tar --zstd -C "$STAGE" -cf "$DIST/.web.tmp" .
SHA="$(sha256sum "$DIST/.web.tmp" | cut -d' ' -f1)"
FNAME="meshtastic-web-$SHA.tar.zst"
mv "$DIST/.web.tmp" "$DIST/$FNAME"
export FNAME SHA WEB_COMMIT MTD_PIN CHANNEL WEB_VERSION SOURCE_COMMIT
python3 - "$DIST/meshtastic-web.frag.json" "$DIST/$FNAME" <<'PYFRAG'
import json, os, sys
sys.path.insert(0, "/builders")
from lib_web import web_fragment
json.dump(web_fragment(os.environ, os.path.getsize(sys.argv[2])), open(sys.argv[1], "w"), indent=2)
PYFRAG
cat > "$DIST/meshtastic-web.provenance.txt" <<PROV
meshtastic-web $CHANNEL $WEB_VERSION
web commit:        $WEB_COMMIT ($UPSTREAM)
smoke-tested with: meshtasticd $MTD_PIN (the lhpc_ref manifest pin)
lhpc recipe:       $LHPC_COMMIT
PROV
echo "PACKED $FNAME  channel=$CHANNEL web=$WEB_COMMIT version=$WEB_VERSION"

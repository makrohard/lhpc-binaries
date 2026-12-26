#!/usr/bin/env bash
# TRUSTED publish stage (host-side, the ONLY job with contents: write). Receives the build
# artifact directory as $1, NEVER executes anything from it, and publishes:
#   1. the CONTENT-ADDRESSED tarball  <stack>-<sha256>.tar.zst   (immutable — never clobbered)
#   2. the provenance text            <stack>-<sha256>.provenance.txt
#   3. the index LAST: SHA256SUMS + index.json (the pointer switch). In index-v3.json only the web client goes
#      live here; every other stack's entry waits in waiting-<run id>.json for builders/publish_waiting.py.
# The index and the waiting files go to the rolling release, packages and what belongs to them to PKG_REL. Publishes are
# serialized across ALL stacks by the workflow's global `publish` concurrency group. Old assets are retained for
# in-flight readers.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/retry.sh"

# A dev web commit must be a commit on upstream main: an ancestor of it, as main may have moved since the
# build. Fetchable alone is not enough: GitHub serves any object of the repo network, a fork's pull request
# too. The branch is named in full (a tag called main would win) and a tag object is no commit.
web_commit_on_main() {   # <git dir> <upstream url> <commit>
  retry 3 git -C "$1" fetch -q --filter=blob:none "$2" refs/heads/main \
    && [ "$(git -C "$1" cat-file -t "$3" 2>/dev/null)" = commit ] \
    && git -C "$1" merge-base --is-ancestor "$3" FETCH_HEAD 2>/dev/null
}

OUT="${1:?artifact dir}"
REL="binaries"            # the index and the waiting files
PKG_REL="binaries"        # new packages, each with its provenance and source file (README, Package releases)
REPO="${GITHUB_REPOSITORY}"

shopt -s nullglob
frags=("$OUT"/*.frag.json)
[ ${#frags[@]} -eq 1 ] || { echo "FAIL: expected exactly one fragment, got ${#frags[@]}" >&2; exit 2; }
FRAG="${frags[0]}"

# TRUSTED workflow context (the fragment/tarball are written by the UNTRUSTED build container and a
# background process there could rewrite them; every security-sensitive field is bound to these).
EXPECTED_STACK="${EXPECTED_STACK:?}"
EXPECTED_BUILDER_COMMIT="${EXPECTED_BUILDER_COMMIT:?}"
EXPECTED_LHPC_COMMIT="${EXPECTED_LHPC_COMMIT:?}"
EXPECTED_CONTAINER_DIGEST="${EXPECTED_CONTAINER_DIGEST:?}"
# The dispatched build target (unset: the Pi's).
EXPECTED_TARGET="${EXPECTED_TARGET:-aarch64-trixie}"
SOURCE_COMMIT="${SOURCE_COMMIT:-}"
# A meshtastic-web build of a pinned upstream commit is a diagnostic: never published (refused before
# anything is fetched; the workflow does not even run this job for it). Either sign refuses it: the
# dispatched source_commit, or the fragment's own "diagnostic" marker (whatever the env carries).
[ "$EXPECTED_STACK" != meshtastic-web ] || [ -z "$SOURCE_COMMIT" ] \
  || { echo "FAIL: meshtastic-web takes no source_commit (a pinned build is a diagnostic)" >&2; exit 4; }
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(4 if not isinstance(d, dict) or "diagnostic" in d else 0)' "$FRAG" \
  || { echo "FAIL: the fragment is a diagnostic build (or unreadable): never published" >&2; exit 4; }
[[ "$EXPECTED_LHPC_COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "FAIL: EXPECTED_LHPC_COMMIT is not a 40-hex sha" >&2; exit 4; }

# The run that publishes (index-v3 `build_run`), checked before anything is fetched or uploaded.
: "${GITHUB_RUN_ID:?the publishing run id}" "${GITHUB_RUN_ATTEMPT:?the publishing run attempt}"
echo "==> Independently re-derive built_from + components from lhpc@${EXPECTED_LHPC_COMMIT} (trusted)"
LHPC_SRC="$(mktemp -d)"
retry 3 git clone --quiet --no-checkout https://github.com/makrohard/loraham-pi-control.git "$LHPC_SRC/lhpc"
retry 3 git -C "$LHPC_SRC/lhpc" fetch --quiet origin "$EXPECTED_LHPC_COMMIT"
git -C "$LHPC_SRC/lhpc" -c advice.detachedHead=false checkout --quiet "$EXPECTED_LHPC_COMMIT"
# The venv runs next to the write token: only LHPC's hash-locked packages, nothing else from PyPI.
[ -f "$LHPC_SRC/lhpc/requirements.txt" ] \
  || { echo "FAIL: lhpc@${EXPECTED_LHPC_COMMIT} has no hash-locked requirements.txt" >&2; exit 4; }
python3 -m venv "$LHPC_SRC/venv"
"$LHPC_SRC/venv/bin/pip" install --quiet --only-binary=:all: --require-hashes --no-deps -r "$LHPC_SRC/lhpc/requirements.txt" >/dev/null
"$LHPC_SRC/venv/bin/pip" install --quiet --no-deps --no-build-isolation "$LHPC_SRC/lhpc" >/dev/null
read -r EXPECTED_BUILT_FROM EXPECTED_COMPONENTS INDEX_URL RECORDING < <(
  BUILDERS_DIR="${BUILDERS_DIR:-builders}" "$LHPC_SRC/venv/bin/python" - "$EXPECTED_STACK" "$SOURCE_COMMIT" <<'PY'
import json, os, sys
sys.path.insert(0, os.environ.get("BUILDERS_DIR", "builders"))
from lib_provenance import derive, index_target
if sys.argv[1] == "meshtastic-web":
    # The client's own commit is upstream's (checked below); the trusted part here is the
    # meshtasticd it is paired with: the lhpc_ref manifest's meshtastic pin.
    bf, comps = "-", {"meshtastic": derive("meshtastic")[1]["meshtastic"]}
    url, rec = "index-v3", []
else:
    bf, comps = derive(sys.argv[1], sys.argv[2])
    url, rec = index_target(sys.argv[1])
print(bf, json.dumps(comps, sort_keys=True, separators=(",", ":")), url,
      json.dumps(rec, separators=(",", ":")))
PY
)
if [ "$EXPECTED_STACK" = meshtastic-web ]; then
  # No ref goes in, so the web commit comes from the build; it must be upstream's own, as the
  # channel says: stable = the commit the release tag `web_version` names, dev = a commit
  # on upstream main. The entry goes into index-v3.json only, under the dispatched channel.
  read -r WEB_COMMIT WEB_CHANNEL_F WEB_VERSION < <(python3 -c 'import json,sys; d=json.load(open(sys.argv[1]))
print(d["components"]["meshtastic-web"], d["channel"], d["web_version"])' "$FRAG")
  [[ "$WEB_COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "FAIL: web commit is not a full sha" >&2; exit 4; }
  [ "$WEB_CHANNEL_F" = "${EXPECTED_CHANNEL:?}" ] || { echo "FAIL: fragment channel $WEB_CHANNEL_F != dispatched $EXPECTED_CHANNEL" >&2; exit 4; }
  WEB_UP=https://github.com/meshtastic/web
  if [ "$WEB_CHANNEL_F" = stable ]; then
    TAGGED="$(retry 3 git ls-remote "$WEB_UP" "refs/tags/$WEB_VERSION*" | BUILDERS_DIR="${BUILDERS_DIR:-builders}" python3 -c '
import os, sys
sys.path.insert(0, os.environ["BUILDERS_DIR"])
from lib_web import peeled_commit
print(peeled_commit(sys.stdin.read(), sys.argv[1]) or "")' "$WEB_VERSION")"
    [ "$TAGGED" = "$WEB_COMMIT" ] || { echo "FAIL: upstream tag $WEB_VERSION is ${TAGGED:-absent}, not $WEB_COMMIT" >&2; exit 4; }
  else
    git init -q "$LHPC_SRC/webcheck"
    web_commit_on_main "$LHPC_SRC/webcheck" "$WEB_UP" "$WEB_COMMIT" \
      || { echo "FAIL: web commit $WEB_COMMIT is not on upstream main" >&2; exit 4; }
  fi
  EXPECTED_BUILT_FROM="$WEB_COMMIT"
  EXPECTED_COMPONENTS="$(python3 -c 'import json,sys; c=json.loads(sys.argv[1]); c["meshtastic-web"]=sys.argv[2]
print(json.dumps(c, sort_keys=True, separators=(",", ":")))' "$EXPECTED_COMPONENTS" "$WEB_COMMIT")"
  INDEX_URL="https://github.com/$REPO/releases/download/$REL/index-v3.json"
fi
[ -n "$EXPECTED_BUILT_FROM" ] && [ -n "$EXPECTED_COMPONENTS" ] && [ -n "$RECORDING" ] || { echo "FAIL: provenance re-derivation failed" >&2; exit 4; }
# The index this publish writes is the one the recipe's manifest names: index.json (schema 2) or
# index-v3.json (schema 3, a history). Anything else is refused before anything is uploaded.
INDEX_NAME="$(BUILDERS_DIR="${BUILDERS_DIR:-builders}" python3 -c '
import os, sys
sys.path.insert(0, os.environ["BUILDERS_DIR"])
from lib_index import index_name
print(index_name(*sys.argv[1:]) or "")' "$INDEX_URL" "$REPO" "$REL")"
[ -n "$INDEX_NAME" ] || { echo "FAIL: the manifest's index_url $INDEX_URL is not an index of release $REL" >&2; exit 4; }
export EXPECTED_STACK EXPECTED_BUILDER_COMMIT EXPECTED_LHPC_COMMIT EXPECTED_CONTAINER_DIGEST EXPECTED_TARGET \
       EXPECTED_BUILT_FROM EXPECTED_COMPONENTS INDEX_NAME RECORDING
echo "expected: stack=${EXPECTED_STACK} built_from=${EXPECTED_BUILT_FROM} components=${EXPECTED_COMPONENTS} index=${INDEX_NAME}"

echo "==> Validate the fragment + artifact (nothing from the build job is trusted)"
python3 - "$FRAG" "$OUT" <<'PY'
import hashlib, json, os, subprocess, sys, tarfile
sys.path.insert(0, os.environ.get("BUILDERS_DIR", "builders"))
from lib_index import SIDECAR, TARGETS, V2_TARGETS, inputs_map, path_allowed, validate_entry   # THE one validator

frag_path, out = sys.argv[1], sys.argv[2]
d = json.load(open(frag_path))
if not isinstance(d.get("stack"), str):
    sys.exit("FAIL: fragment has no stack id")

# BIND every security-sensitive claim to TRUSTED context — the fragment is untrusted output.
EXP_STACK = os.environ["EXPECTED_STACK"]
if d["stack"] != EXP_STACK:
    sys.exit(f"FAIL: fragment stack {d['stack']!r} != dispatched {EXP_STACK!r}")
_binds = {"builder_commit": os.environ["EXPECTED_BUILDER_COMMIT"],
          "lhpc_commit": os.environ["EXPECTED_LHPC_COMMIT"],
          "container_digest": os.environ["EXPECTED_CONTAINER_DIGEST"],
          "target": os.environ["EXPECTED_TARGET"],
          "built_from": os.environ["EXPECTED_BUILT_FROM"]}
for k, v in _binds.items():
    if str(d.get(k)) != v:
        sys.exit(f"FAIL: fragment {k}={d.get(k)!r} != trusted {v!r}")
if d.get("components") != json.loads(os.environ["EXPECTED_COMPONENTS"]):
    sys.exit(f"FAIL: fragment components != trusted re-derivation {os.environ['EXPECTED_COMPONENTS']}")

# A fragment IS an index entry plus its stack id and minus the url (added at merge time):
# validate it with EXACTLY the rules every preserved entry must satisfy — one rule set, one
# implementation (two similar validators drift, and the weaker one decides; audit finding).
probe = {k: v for k, v in d.items() if k not in ("stack", "channel", "web_version")}
probe["url"] = "https://example.invalid/" + str(d.get("filename", ""))
# index.json holds the Pi's entry only; index-v3.json every target's.
err = validate_entry(d["stack"], probe, tuple(TARGETS) if os.environ["INDEX_NAME"] == "index-v3.json" else V2_TARGETS)
if err:
    sys.exit("FAIL: " + err)

tar_path = os.path.join(out, d["filename"])
if not os.path.isfile(tar_path):
    sys.exit(f"FAIL: artifact {d['filename']} missing")
# RECOMPUTE hash + size — the fragment's numbers are claims, not facts.
h = hashlib.sha256()
with open(tar_path, "rb") as fh:
    for chunk in iter(lambda: fh.read(1 << 20), b""):
        h.update(chunk)
if h.hexdigest() != d["sha256"]:
    sys.exit("FAIL: recomputed sha256 differs from fragment")
if os.path.getsize(tar_path) != d["size"]:
    sys.exit("FAIL: recomputed size differs from fragment")

# Member validation: regular files/dirs only, relative, no '..', sane top-level prefixes.
MAX_MEMBERS = 20000
MAX_MEMBER_BYTES = 512 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
zstd = subprocess.Popen(["zstd", "-dc", tar_path], stdout=subprocess.PIPE)
seen_names, members, total, sidecars = set(), 0, 0, []
try:
    with tarfile.open(fileobj=zstd.stdout, mode="r|") as tf:
        for m in tf:
            members += 1
            if members > MAX_MEMBERS:
                sys.exit(f"FAIL: archive exceeds {MAX_MEMBERS} members")
            if not (m.isreg() or m.isdir()):
                sys.exit(f"FAIL: non-regular tar member {m.name!r} ({m.type!r})")
            # LITERAL prefix strip: `lstrip("./")` removes a CHARACTER SET, turning
            # "../../src/evil" into "src/evil" and erasing the traversal we mean to catch.
            raw = m.name
            name = raw[2:] if raw.startswith("./") else raw
            if name in ("", "."):
                continue                      # the archive root itself ("." / "./")
            if raw.startswith("/") or ".." in raw.split("/") or ".." in name.split("/"):
                sys.exit(f"FAIL: escaping tar member {raw!r}")
            if name in seen_names:
                sys.exit(f"FAIL: duplicate tar member {raw!r}")
            seen_names.add(name)
            # PER-STACK extraction scope: an artifact may only carry files within its own stack's
            # trees — never another stack's paths (which it would overwrite in the shared root).
            if name and not path_allowed(name, m.isdir(), EXP_STACK):
                sys.exit(f"FAIL: member {raw!r} outside {EXP_STACK} extraction scope")
            if m.isreg():
                if m.size > MAX_MEMBER_BYTES:
                    sys.exit(f"FAIL: member {raw!r} expands to {m.size} bytes")
                total += m.size
                if total > MAX_TOTAL_BYTES:
                    sys.exit(f"FAIL: archive expands beyond {MAX_TOTAL_BYTES} bytes")
                # The build-input sidecar's bytes are what a box's `is_built` compares; their
                # digest becomes the schema-3 entry's `inputs`, read here, never from the fragment.
                if name.split("/")[-1] == SIDECAR:
                    if m.size > 65536:
                        sys.exit(f"FAIL: {raw!r} is larger than a build-input record")
                    sidecars.append(hashlib.sha256(tf.extractfile(m).read()).hexdigest())
        # The end marker ends the member loop, not the stream: tar pads its last record with zero
        # bytes. Read on to EOF (closing the pipe early cut zstd off mid-write: EPIPE, a nonzero
        # exit on an intact archive) and require every byte after the marker to be zero.
        while chunk := tf.fileobj.read(1 << 16):
            if chunk.count(0) != len(chunk):
                sys.exit("FAIL: data after the tar end marker")
            total += len(chunk)
            if total > MAX_TOTAL_BYTES:
                sys.exit(f"FAIL: archive expands beyond {MAX_TOTAL_BYTES} bytes")
finally:
    if zstd.stdout:
        zstd.stdout.close()
    zstd.wait()
if zstd.returncode != 0:
    sys.exit("FAIL: zstd decompression failed")
prov = os.path.join(out, f"{d['stack']}.provenance.txt")
if not os.path.isfile(prov):
    sys.exit("FAIL: provenance file missing")
if os.environ["INDEX_NAME"] == "index-v3.json":
    inputs, err = inputs_map(json.loads(os.environ["RECORDING"]), sidecars)
    if err:
        sys.exit("FAIL: " + err)
    json.dump(inputs, open("dist-inputs.json", "w"))
print(f"VALIDATED {d['filename']} ({d['size']} bytes) smoke={d['smoke']}")
PY

STACK="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["stack"])' "$FRAG")"
FNAME="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["filename"])' "$FRAG")"
SHA="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$FRAG")"

echo "==> Re-apply the headless package policy in the trusted publisher"
# A tampered runtime_deps list must not smuggle a graphics/audio package past the build gate.
source "builders/headless-policy.sh"
mapfile -t RTDEPS < <(python3 -c 'import json,sys; [print(p) for p in json.load(open(sys.argv[1]))["runtime_deps"]]' "$FRAG")
headless_deps_check "publish:${STACK}" "${RTDEPS[@]:-}" || exit 6
PROV_NAME="${STACK}-${SHA}.provenance.txt"
cp "$OUT/${STACK}.provenance.txt" "$OUT/$PROV_NAME"

echo "==> Ensure the package release exists"
python3 -c 'import os, sys
sys.path.insert(0, os.environ.get("BUILDERS_DIR", "builders"))
from release import PACKAGE_RELEASES
sys.exit(sys.argv[1] not in PACKAGE_RELEASES)' "$PKG_REL" \
  || { echo "FAIL: $PKG_REL is not one of the package releases in release.py, so nothing would find its packages" >&2; exit 4; }
gh release view "$PKG_REL" >/dev/null 2>&1 || \
  gh release create "$PKG_REL" --title "lhpc packages ($PKG_REL)" \
    --notes "Packages for LHPC, each with its provenance and source file. LHPC finds them through index-v3.json in the release $REL." \
    --latest=false
# Complete files only: an upload that breaks off can leave its name behind (state "starter"). The repeat replaces that.
HAVE="$(gh release view "$PKG_REL" --json assets --jq '.assets[] | select(.state == "uploaded").name')"
N="$(wc -l <<< "$HAVE")"
[ "$N" -lt 900 ] || echo "::warning::release $PKG_REL has $N files, GitHub takes 1000: move on (README, Package releases)"
put() {   # <file>: into the package release, unless it is there: its name is its content
  if grep -qxF "$(basename "$1")" <<< "$HAVE"; then
    echo "$(basename "$1") already published"
  else
    gh release upload "$PKG_REL" "$1" --clobber
  fi
}

if [ "$STACK" = meshcom ]; then
  # GPLv2 §3: the artifact ships QEMU, so its complete corresponding source must be published with it.
  # It goes up FIRST, so no index ever points at an artifact whose source is not already there.
  echo "==> QEMU source companion: exactly one, content-addressed, named by the artifact"
  srcs=("$OUT"/meshcom-qemu-source-*.tar.zst)
  [ ${#srcs[@]} -eq 1 ] && [ -f "${srcs[0]}" ] || { echo "FAIL: expected exactly one meshcom-qemu-source-*.tar.zst" >&2; exit 4; }
  QSRC="$(basename "${srcs[0]}")"; QSHA="$(sha256sum "${srcs[0]}" | cut -d' ' -f1)"
  [ "$QSRC" = "meshcom-qemu-source-$QSHA.tar.zst" ] || { echo "FAIL: $QSRC is not named by its sha256" >&2; exit 4; }
  tar --zstd -xOf "$OUT/$FNAME" --wildcards './build/tool-cache/qemu-xtensa/*/qemu/share/doc/qemu/SOURCE' \
    | grep -qF "$QSRC" || { echo "FAIL: the artifact's QEMU SOURCE note does not name $QSRC" >&2; exit 4; }
  put "${srcs[0]}"
  QV="$(mktemp -d)"; retry 3 gh release download "$PKG_REL" --pattern "$QSRC" --dir "$QV" --clobber
  echo "$QSHA  $QV/$QSRC" | sha256sum -c - >/dev/null || { echo "FAIL: uploaded source digest mismatch" >&2; exit 4; }
  echo "source companion verified"
fi

echo "==> Upload the immutable asset (skip when the identical digest already exists)"
put "$OUT/$FNAME"
gh release upload "$PKG_REL" "$OUT/$PROV_NAME" --clobber

echo "==> Verify the uploaded asset digest (download-back, hash)"
VDIR="$(mktemp -d)"
retry 3 gh release download "$PKG_REL" --pattern "$FNAME" --dir "$VDIR" --clobber
echo "$SHA  $VDIR/$FNAME" | sha256sum -c - >/dev/null || { echo "FAIL: uploaded asset digest mismatch" >&2; exit 4; }
echo "uploaded asset verified"

# The one file no box reads: this run's entry, held back until the test lab has passed it.
WAITING=""
if [ "$INDEX_NAME" = index-v3.json ] && [ "$STACK" != meshtastic-web ]; then WAITING="waiting-${GITHUB_RUN_ID}.json"; fi
export WAITING
echo "==> Merge into ${WAITING:-$INDEX_NAME} (authenticated read of ${INDEX_NAME}, fail-hard); index uploaded LAST"
python3 - "$REPO" "$REL" "$PKG_REL" "$FRAG" <<'PY'
import json, os, subprocess, sys, time
sys.path.insert(0, os.environ.get("BUILDERS_DIR", "builders"))
from lib_index import (SCHEMA, SCHEMA_V3, load_index, load_index_v3, merge_v3, v3_size_error,
                       validate_entry, validate_entry_v3)
from release import Release, package_url

repo, rel, pkg_rel, frag_path = sys.argv[1:]
frag = json.load(open(frag_path))
stack = frag.pop("stack")
if stack != os.environ["EXPECTED_STACK"]:      # bound in the validator too; enforce again here
    sys.exit("FAIL: fragment stack != dispatched stack")
frag["url"] = package_url(repo, pkg_rel, frag["filename"])

# Read the CURRENT index through the authenticated API. ONLY a positively identified missing
# index.json counts as empty — any network/JSON/schema error is fatal (a transient failure must
# never wipe the other stacks; that was a live audit finding). A missing index-v3.json is fatal
# too: it is a history, and an empty one replacing it would lose every stack's entries.
names = subprocess.run(
    ["gh", "release", "view", rel, "--json", "assets", "--jq", ".assets[].name"],
    capture_output=True, text=True)
if names.returncode != 0:
    sys.exit("FAIL: cannot list release assets: " + names.stderr.strip())
name = os.environ["INDEX_NAME"]
v3 = name == "index-v3.json"
idx = {"schema": SCHEMA_V3 if v3 else SCHEMA, "stacks": {}}
if name in names.stdout.split():
    got = subprocess.run(
        ["gh", "api", "repos/%s/releases/tags/%s" % (repo, rel)],
        capture_output=True, text=True)
    if got.returncode != 0:
        sys.exit("FAIL: cannot read release via API")
    asset_id = next(a["id"] for a in json.loads(got.stdout)["assets"]
                    if a["name"] == name)
    raw = subprocess.run(
        ["gh", "api", "-H", "Accept: application/octet-stream",
         "repos/%s/releases/assets/%s" % (repo, asset_id)], capture_output=True)
    if raw.returncode != 0:
        sys.exit("FAIL: cannot download current " + name)
    # malformed JSON => hard fail (exception); load_index_v3 also revalidates every entry
    idx, err = (load_index_v3 if v3 else load_index)(json.loads(raw.stdout))
    if err:
        sys.exit("FAIL: " + err + " -- refusing to publish")
    # Keep the index this publish is about to REPLACE, byte-for-byte, as its own asset. It is
    # what `rollback.yml` restores from when a candidate turns out to be wrong, and the only
    # copy of the previous pointer that survives the switch below.
    if not v3:
        open("dist-index-prev.json", "wb").write(raw.stdout)
elif v3 or any(n.startswith("new-") and n.endswith("-" + name) for n in names.stdout.split()):
    sys.exit("FAIL: release %s has no %s -- refusing to publish into an empty history (a release's first one is "
             "created by hand; for one that a broken switch left as new-<number>-%s see README, Rolling back)"
             % (rel, name, name))
if v3:
    # The HISTORY: this entry first, an older build of the same composition replaced, every
    # other composition kept. index.json, SHA256SUMS and index.prev.json are not touched.
    frag["inputs"] = json.load(open("dist-inputs.json"))
    frag["published_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    # Which run published it (the runner's own environment, never the build job's fragment).
    frag["build_run"] = "%s.%s" % (os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
    err = validate_entry_v3(stack, frag)
    if err:
        sys.exit("FAIL: " + err)
    if os.environ["WAITING"]:
        # One run, one build: the test lab and publish-waiting know a build by its run id alone. So the waiting file
        # is written once and never replaced, and a run that is run again has nothing to add to its first build.
        known = list(idx["stacks"].values())
        try:
            known += json.loads(Release(repo, rel).read_asset(os.environ["WAITING"]))["stacks"].values()
        except FileNotFoundError:
            pass
        made = {e["sha256"] for entries in known for e in entries
                if e.get("build_run", "").partition(".")[0] == os.environ["GITHUB_RUN_ID"]}
        if made - {frag["sha256"]}:
            sys.exit("FAIL: this run has made another build already -- start a new build-binary run")
        if made:
            sys.exit(0)     # no dist-index.json: nothing to upload
    text = json.dumps(merge_v3(idx, stack, frag), indent=2, sort_keys=True)
    err = v3_size_error(text)
    if err:
        sys.exit("FAIL: " + err + " -- refusing to publish")
    if os.environ["WAITING"]:       # an index of this one entry
        text = json.dumps(merge_v3({"schema": SCHEMA_V3, "stacks": {}}, stack, frag), indent=2, sort_keys=True)
    open("dist-index.json", "w").write(text)
    sys.exit(0)

# Revalidate every PRESERVED entry with the SAME rules the new one passes: a corrupted
# neighbour must not ride along into the new index.
for sid, e in sorted(idx["stacks"].items()):
    err = validate_entry(sid, e)
    if err:
        sys.exit("FAIL: existing " + err + " -- refusing to publish")
err = validate_entry(stack, frag)
if err:
    sys.exit("FAIL: " + err)

idx["stacks"][stack] = frag
json.dump(idx, open("dist-index.json", "w"), indent=2, sort_keys=True)
with open("dist-SHA256SUMS", "w") as fh:
    for sid in sorted(idx["stacks"]):
        e = idx["stacks"][sid]
        fh.write(e["sha256"] + "  " + e["filename"] + "\n")
print(json.dumps(idx, indent=2))
PY
if [ -n "$WAITING" ]; then
  if [ ! -f dist-index.json ]; then echo "this run's build waits or is public already: nothing to do"; exit 0; fi
  mv dist-index.json "$WAITING"
  # Never with --clobber: GitHub refuses a second file of a name, also when the list read above did not show the first.
  gh release upload "$REL" "$WAITING" || {
    echo "FAIL: the upload of $WAITING broke off, or the file is there already. Run this job again; if it ends here again," \
      "start a new build-binary run" >&2
    exit 1
  }
  echo "waiting: ${FNAME} is in release '$PKG_REL', its entry in $WAITING (index-v3 unchanged; publish-waiting makes it public)"
  exit 0
fi
if [ "$INDEX_NAME" = index-v3.json ]; then
  mv dist-index.json index-v3.json
  python3 "${BUILDERS_DIR:-builders}/release.py" "$REPO" "$REL" index-v3.json   # the pointer switch — LAST
  echo "published ${FNAME} to release '$PKG_REL' (index-v3 switched)"
  exit 0
fi
mv dist-index.json index.json
mv dist-SHA256SUMS SHA256SUMS
# The previous pointer goes up BEFORE the new one: after the switch below there is no other
# copy of it, and a rollback that cannot read it has nothing to restore.
if [ -f dist-index-prev.json ]; then
  mv dist-index-prev.json index.prev.json
  gh release upload "$REL" index.prev.json --clobber
fi
gh release upload "$REL" SHA256SUMS --clobber
python3 "${BUILDERS_DIR:-builders}/release.py" "$REPO" "$REL" index.json        # the pointer switch — LAST
echo "published ${FNAME} to release '$PKG_REL' (index switched)"

# lhpc-binaries

Prebuilt binaries for the **long-compiling** [lhpc](https://github.com/makrohard/loraham-pi-control)
stacks, so a Raspberry Pi can install them in seconds instead of compiling for hours.

## Contents
- [Targets](#targets)
- [What's here](#whats-here)
- [How a binary is produced](#how-a-binary-is-produced)
- [index.json (schema 2)](#indexjson-schema-2)
- [index-v3.json (schema 3)](#index-v3json-schema-3)
- [meshtastic-web (index-v3.json only)](#meshtastic-web-index-v3json-only)
- [Trust](#trust)
- [Updating a binary](#updating-a-binary)
- [Rolling back](#rolling-back)
- [Scope](#scope)
- [Licenses & attribution](#licenses--attribution)

## Targets
The build targets (dispatch input `target`, [builders/target.sh](builders/target.sh)):

| Target | Userland | Stacks built | Index |
|---|---|---|---|
| `aarch64-trixie` | Raspberry Pi OS on Pi Zero 2 W, Pi 4, Pi 5 (Debian 13 + the Raspberry Pi archive) | every stack | the one the `lhpc_ref` manifest names: `index.json` or `index-v3.json` |
| `amd64-trixie` | a PC on Debian 13 | every stack but meshtastic-web | `index-v3.json` only |
| `amd64-resolute` | a PC on Ubuntu 26.04 | every stack but meshtastic-web | `index-v3.json` only |

A PC target refuses only the Meshtastic web client: it is a browser client with no machine code, built once on
the Pi target, and a PC installs that same build. A PC build leaves out lgpio (lhpc names it Pi-only), so a PC
daemon is built without it and drives the USB sticks only. That needs daemon v1.7.3 or later (the `lhpc_ref`
manifest's pin, or `source_commit` when set): an older daemon does not build on a PC (`lgpio.h: No such file or
directory`).

## What's here
- `.github/workflows/build.yml` — one-click builder (**Actions → build-binary → Run workflow**).
- `.github/workflows/publish-waiting.yml` — makes builds public that the test lab has passed (Waiting builds, below).
- `builders/` — the per-stack build recipes (run inside the target's digest-pinned container).
- Binaries themselves are **GitHub Release assets** (not in the git tree), listed in `index.json`
  (the Pi's entry per stack, for controllers that still read it) and `index-v3.json` (every target's entries, newest first).

## How a binary is produced
Four jobs: 2 and 3 run after 1, 4 only when all three are green:

1. **build** — GitHub's native runner of the target's CPU (arm64 or x64), compiling inside a digest-pinned
   **`debian:trixie`** or **`ubuntu:26.04`** container. The container executes UNTRUSTED upstream build systems, so it
   sees only read-only builder scripts and a separate output directory — **no git checkout, no
   credentials** (the job runs `contents: read` with a credential-free checkout). It installs
   lhpc (pure Python) at an EXACTLY resolved ref (no fallback — a typo fails the build) and
   drives lhpc's own build recipe at the chosen `source_commit`. A mandatory smoke test gates
   the artifact (`smoke_test=false` produces a build-only diagnostic that can never be
   published). Result leaves as a workflow artifact (links and special files are dropped first).
2. **runtime-test** — a FRESH container of the target (no Raspberry Pi archive on a PC) withOUT any
   build toolchain installs the declared `runtime_deps` and the test harness's own tools (a library
   that only the harness brought in fails the test), extracts the tarball into a clean root,
   checks the full ELF dependency closure (an `aarch64-trixie` daemon must link lgpio: one built
   without it runs the USB sticks only), and runs the SAME smoke test again — proving the artifact
   runs on a clean box of the target, not just in the build environment. The web client has no
   `runtime_deps` and a smoke test of its own ([meshtastic-web](#meshtastic-web-index-v3json-only)).
3. **source-check** — meshcom only (the other stacks skip its steps): rebuilds the QEMU source companion
   (see [Licenses](#licenses--attribution)) offline and boots the artifact's own firmware on the result.
4. **publish** — the only job with `contents: write`, serialized across ALL stacks by a global
   concurrency group. It re-validates and RE-HASHES everything (never executing anything from
   the artifact), re-derives the provenance from LHPC in a venv that installs only LHPC's
   hash-locked `requirements.txt`, uploads the **content-addressed** asset
   `<stack>-<sha256>.tar.zst` (immutable, old assets retained) plus a plain-text provenance file
   (for meshcom the QEMU source companion goes up first) to the package release (Package releases, below),
   and uploads the index LAST: the one the `lhpc_ref` manifest's `[stack.binary] index_url` names.
   `index.json` is switched at once (the one it replaces is saved as `index.prev.json`). For
   `index-v3.json` the build waits first (next section); only a meshtastic-web client is public at once,
   its whole check is in its build. A transient index-read failure aborts the publish — it can never
   wipe the other stacks' entries.

## Waiting builds: public only after the test lab
A build for `index-v3.json` is uploaded, but its entry goes into `waiting-<run id>.json` in the release `binaries`: an
index-v3 of that one entry. No controller reads that file, so no box installs the build yet. By hand:

1. **build-binary** (one run per stack and target); note the run ids.
2. In loraham-pi-control, **testlab** on the LHPC commit they were built from, with `release_verify` and `waiting` =
   the run ids: it installs these, not the public ones (a PC build: `pc_verify` instead). It covers meshcom and
   meshtastic; the lab simulates the daemon, so a daemon build is not checked there. A build for Ubuntu 26.04
   (`amd64-resolute`) runs in no lab job; `install-pc` installs it once it is public.
3. Green: **publish-waiting** here with `runs` = the same ids. It moves all entries into `index-v3.json` in one
   upload with `published_at` = now, reads the index back and deletes the files. A run without a waiting file or a
   public entry, a missing or changed artifact of a waiting build, or a later build of the same stack and target that
   is public already stops it with nothing changed; a repeat leaves the index as it is. A run has one build: when it is
   run again and makes another one, its publish job refuses that. Start a new **build-binary** run instead.

A build that fails in the lab needs nothing: its file stays unread.

## Package releases
GitHub takes 1000 files per release. The index files and the waiting files are in the release `binaries`. A package is in
the release its entry's `url` names, `binaries` or `binaries-2`, with its provenance and, for meshcom, the source of QEMU
beside it. New packages go to `binaries`: `PKG_REL` in [builders/publish.sh](builders/publish.sh). The first publish into
a release that does not exist creates it, and from 900 files on each publish prints a warning in its run. Nothing is
moved or deleted, so every package stays valid when `PKG_REL` changes, forth or back.

The names are a fixed list, `PACKAGE_RELEASES` in [builders/release.py](builders/release.py); anything else is refused.
LHPC's test lab and the release bot have the same list. A further release goes into all three before `PKG_REL` names it.

## index.json (schema 2)
`{schema: 2, stacks: {<stack>: {filename, url, sha256, size, built_from,
components: {<lhpc component id>: <commit>}, lhpc_commit, builder_commit, target, os,
container_digest, runtime_deps, smoke: {mode, result}, extract_to}}}` — `components` holds the
commits the artifact was built from; `built_from` is display-only.

## index-v3.json (schema 3)
The index the current lhpc reads
([how it picks an entry](https://github.com/makrohard/loraham-pi-control/blob/main/docs/provenance.md#the-binary-channel)).
A v3 publish does not touch `index.json`, `SHA256SUMS` or `index.prev.json`.
`{schema: 3, stacks: {<stack>: [<entry>, …]}}`, each list newest first. An entry is a schema-2 entry plus:
- `inputs`: `{<component id>: <sha256>}`, the digest of the `.lhpc-build-inputs` file inside the
  artifact (what the controller's `is_built` compares), computed by the publisher from the
  artifact, never taken from the build job. Keys: the components the artifact covers
  (`[stack.binary] covers`) that record `build_inputs` or `asset_inputs` (meshtastic: `meshtastic`;
  meshcom: `meshcom-qemu`; daemon: none, `{}`); a component outside `covers`, such as the web
  client, is not in the artifact and is not a key. More than one such component, or another
  number of sidecars in the artifact, refuses the publish.
- `published_at`: UTC `YYYY-MM-DDTHH:MM:SSZ`, the time it went into this index.
- `build_run`: `"<run id>.<run attempt>"` of the publishing workflow run (from the runner's
  `GITHUB_RUN_ID` and `GITHUB_RUN_ATTEMPT`). Optional: entries published before it have none.

A **composition** is (`target`, `components`, `inputs`, and the web client's `channel`). An entry that goes public is put first; an older
entry of the same composition (a rebuild) is replaced, every other composition is kept. The
history is never cut by a count, and assets are never deleted. One entry is 1 to 2 KB; the
controller reads at most 1 MiB, and a publish that would grow the file past that is refused.
Any other entry leaves it only by `withdraw-v3` (see [Rolling back](#rolling-back)).
A release without `index-v3.json` refuses the publish (an empty history would replace every
stack's entries); a release's first one is uploaded by hand.

## meshtastic-web (index-v3.json only)
The Meshtastic browser client as its own artifact, for the controller's `stable` and `dev` web selectors (its
`binary` selector uses the manifest's own pinned release and never reads this). Run **build-binary** with
`stack = meshtastic-web`, the `channel`, and an `lhpc_ref`; there is no ref for the client itself:
- `dev`: upstream `main` HEAD at run time (`git ls-remote`), built with upstream's recipe (`pnpm install
  --frozen-lockfile`, `pnpm run build`) under a sha256-pinned Node 24 and JDK 21 (Eclipse
  Temurin, build time only); `web_version` is upstream's nightly label `nightly-<newest release tag>-<12 hex>`;
- `stable`: the newest upstream release, taken from the container that upstream publishes with it (the layer with the
  client, checked against its sha256); `web_version` is its tag. The release's `build.tar` is not used: it lacks files.
- a `dev` run with `source_commit` (40 hex, an upstream commit) builds and smoke-tests that commit instead of
  `main` HEAD: a diagnostic (to bisect a red dev smoke) that is never published.
The artifact holds only `build/tools/meshtastic-web/web/`, the client as meshtasticd serves it. A client fails the
build when it names a .wasm or .woff2 file that it does not have; the names are read as upstream's build writes them, as a
whole address (`/fonts/x.woff2`), and a client without such a name of each kind fails too. Its entry
carries `channel`, `web_version` and `components = {meshtastic-web: <client commit>, meshtastic: <meshtasticd
commit>}`: the client was smoke-tested against that meshtasticd, the `lhpc_ref` manifest's pin, taken from its own
index-v3 meshtastic entry (publish that first). The smoke (runtime-test job, a clean Trixie container) runs that
meshtasticd on SimRadio with `RootPath` = the client; headless Chromium connects through the client's own HTTP dialog
(switching it to HTTPS as a user does where the client offers the choice: the client defaults local addresses to HTTP; a switch the client fixed on HTTPS is left as it is) and must show the node's long name (read from the daemon's log) as connected within 120 s; the same client with its
main bundle truncated must FAIL that check. The publisher checks the client commit against upstream (a stable tag must
name it; a dev commit must be on upstream `main`) and files the entry under the dispatched channel.

## Trust
Binaries are served from this **public** repo over HTTPS and verified by **sha256 + size**
(recorded in the index) on the box — the same trust anchor lhpc already uses for source. No
signing keys. Every artifact records the exact source commits, lhpc recipe commit, builder
commit and container digest it was produced from.

## Updating a binary
Actions → **build-binary** → Run workflow → pick the `stack` and the `target`, paste an **exact 40-hex
loraham-pi-control commit SHA** as `lhpc_ref` (the immutable recipe a publishing build is built
from), for a native stack optionally set `source_commit`, and Run (the web client:
[meshtastic-web](#meshtastic-web-index-v3json-only)). No controller change, no manifest edit, no keys. A build for
`index-v3.json` then waits: the test lab and publish-waiting make it public (see Waiting builds). A meshtastic-web
client is public at once.

`lhpc_ref` is **required** and, for a build that publishes, must be a full commit SHA — the recipe
is pinned into the artifact's provenance. A branch/tag is accepted **only** with `smoke_test=false`,
which is a build-only diagnostic run that never reaches the release.

## Rolling back

`mode` = `restore` (the default) works on `index.json` only; `withdraw-v3` (below) on `index-v3.json`.

Every artifact ever published is still there (content-addressed, never clobbered) and the `index.json`
the last publish into it replaced is kept as `index.prev.json`. So pointing a stack back at an earlier
build is a POINTER move, not a rebuild: Actions → **rollback-binary** → `stacks`
(comma-separated), optionally `snapshot_json` (the index to restore from — blank means "undo
the last publish") and `expect_json` (`{"<stack>": <the entry you published>}`).

It runs in the publisher's own concurrency group and refuses rather than guesses:

- with `expect_json`, the live entry must be the one it names — otherwise someone published in
  between, and that is reported as a **conflict**, never overwritten; without it the run warns and
  restores;
- the entry it restores must pass the same validator a publish passes, its artifact must still
  exist in the release its `url` names, `binaries` or `binaries-2`, and its bytes must hash to the
  recorded sha256;
- the index is read back after the switch and compared, so an upload that did not take effect
  is never reported as a successful rollback.

Nothing from an artifact is executed: names, bytes and hashes only.

An index is replaced by a new file beside it: `new-<number>-<name>` goes up first, then the live file is deleted and the
new one renamed. A run that ends between those two calls leaves only the new one, and every later publish refuses.
Until it has its name (here `index-v3.json`), no box with LHPC 0.12.11 or later can install or update a binary. The
third command must print `3` and a number for each stack; then the last one repairs the release:

```bash
R=repos/makrohard/lhpc-binaries/releases
ID=$(gh api $R/tags/binaries --jq '[.assets[] | select((.name | test("^new-[0-9]+-index-v3.json$")) and .state == "uploaded")]
  | max_by(.name).id')
gh api -H "Accept: application/octet-stream" $R/assets/$ID | jq -c '.schema, (.stacks | map_values(length))'
gh api -X PATCH $R/assets/$ID -f name=index-v3.json
```

Without such a file the live index is still there: run the publish again.

`mode` = `withdraw-v3` removes entries from `index-v3.json` instead, each named by its exact key
in `keys_json` (`{"<stack>": [[filename, sha256, fp, comp], …]}`, the release bot's `entry_key`:
`fp`/`comp` = the first 16 hex of the sha256 of the entry's / its composition's canonical JSON;
its stacks = `stacks`). Per key: live → removed; absent, but the same filename + sha256 live
under another key (another publisher's entry) → the run fails and nothing is uploaded; absent →
already withdrawn. The upload is read back. Artifacts stay published.

## Scope
`meshtastic` (meshtasticd, headless), `meshcom` (qemu-system-xtensa + firmware + bridge), `daemon` and
`meshtastic-web` (the browser client).
The trivial single-file and Python stacks stay source-built.

## Licenses & attribution

The build tooling in this repo is MIT ([LICENSE](LICENSE)). The **release assets are builds of
other projects**, each under its own license; the exact source commit of every component is
recorded per artifact in its index entry (`components` map) and in the `.provenance.txt` beside it.

- **`daemon`** — the [LoRaHAM daemon](https://github.com/makrohard/LoRaHAM_Daemon) · GPL-3.0 ·
  original author **Alexander Walter** ([LoRaHAM project](https://github.com/LoRaHAM)); includes
  [RadioLib](https://github.com/jgromes/RadioLib) (© Jan Gromeš, MIT) compiled in. Where lhpc's
  manifest declares the `libch341` source, the artifact also carries the Meshstick library
  `loraham_daemon/lib/libloraham-ch341.so`: pine64's
  [libch341-spi-userspace](https://github.com/pine64/libch341-spi-userspace) (GPL-2.0-or-later, at the
  commit in `components`) with the daemon's adapter; it needs `libusb-1.0-0` at run time.
- **`meshtastic`** — `meshtasticd` built from
  [meshtastic/firmware](https://github.com/meshtastic/firmware) · © Meshtastic contributors ·
  GPL-3.0.
- **`meshtastic-web`** — the client of [meshtastic/web](https://github.com/meshtastic/web) ·
  © Meshtastic contributors · GPL-3.0.
- **`meshcom`** — `qemu-system-xtensa` built from
  [Espressif's QEMU fork](https://github.com/espressif/qemu)
  (tag `esp-develop-9.2.2-20261109`) plus a temporary patch whose source is
  [meshcom-qemu-raspi `patches/qemu/`](https://github.com/makrohard/meshcom-qemu-raspi/tree/main/patches/qemu)
  (submitted upstream as [espressif/qemu#183](https://github.com/espressif/qemu/pull/183)) · GPL-2.0,
  with QEMU's licence texts and a `SOURCE` note shipped in `qemu/share/doc/qemu/` of the artifact and the complete patched source beside it as
  `meshcom-qemu-source-<sha256>.tar.zst`; the
  [MeshCom firmware](https://github.com/icssw-org/MeshCom-Firmware) (© ICSSW, MIT); and the
  [MeshCom bridge](https://github.com/makrohard/meshcom-loraham-bridge) (MIT).

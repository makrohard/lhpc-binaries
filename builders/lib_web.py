"""Pure helpers of the meshtastic-web builder and its lab smoke (no network, no subprocess)."""

import os
import re


def pick_daemon_entry(idx, pin):
    """The meshtasticd to smoke-test a web client against: the first (newest) schema-3 meshtastic
    entry of the Pi target built from the controller's `meshtastic` pin, or None. The web client is
    built and smoke-tested on the Pi target only, so a PC entry of the same pin is never taken."""
    for e in idx.get("stacks", {}).get("meshtastic", []):
        if e["target"] == "aarch64-trixie" and e["components"].get("meshtastic") == pin:
            return e
    return None


def peeled_commit(ls_remote, tag):
    """The commit a release tag names, from `git ls-remote <repo> refs/tags/<tag>*` output: the
    peeled `^{}` line for an annotated tag, else the tag's own line. None when the tag is absent."""
    rows = dict(reversed(line.split("\t", 1)) for line in ls_remote.splitlines() if "\t" in line)
    for ref in (f"refs/tags/{tag}^{{}}", f"refs/tags/{tag}"):
        sha = rows.get(ref, "")
        if re.fullmatch(r"[0-9a-f]{40}", sha):
            return sha
    return None


def arm64_image(index):
    """The digest of the linux/arm64 image in a container's index, or None. The client is the same for every processor."""
    for m in index["manifests"]:
        if (m["platform"]["os"], m["platform"]["architecture"]) == ("linux", "arm64"):
            return m["digest"]
    return None


def client_layer(image, config):
    """The sha256 of the one layer of upstream's container that the built client was added with, or None. The commands stand
    in the image's config, also those that made no layer; the digests stand in the image, in the same order."""
    steps = [h.get("created_by", "") for h in config["history"] if not h.get("empty_layer")]
    if len(steps) != len(image["layers"]):
        return None
    found = [layer["digest"] for step, layer in zip(steps, image["layers"]) if re.match(r"ADD \S*/web/dist \.(\s|$)", step)]
    return found[0].removeprefix("sha256:") if len(found) == 1 else None


def missing_files(served):
    """The .wasm and .woff2 files that the scripts and styles of the client in `served` name and that are not there, sorted.
    A browser asks for them only when it needs them, so the page opens without them. Upstream's build writes each as a whole
    address (`/fonts/A.woff2`). A client without one of each kind is written in another way, and not all was checked: ValueError."""
    named = set()
    for folder, _, files in os.walk(served):
        for name in files:
            if name.endswith((".js", ".css")):
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
                    named.update(re.findall(r"""["'`(](/[^"'`()\s]{1,200}\.(?:wasm|woff2))\b""", f.read()))
    if {n.rpartition(".")[2] for n in named} != {"wasm", "woff2"}:
        raise ValueError("the client names no .wasm or no .woff2 file by its whole address: this check does not see them any more")
    return sorted(n for n in named if not os.path.isfile(os.path.join(served, n[1:])))


def main_bundle(index_html):
    """The client's main bundle: the module script index.html loads (the file the broken-client
    control truncates). None when there is none."""
    m = re.search(r'<script[^>]*type="module"[^>]*src="/?([^"]+)"', index_html)
    return m.group(1) if m else None


def web_fragment(env, size):
    """The meshtastic-web build fragment (an index entry minus its url) from the builder's env.
    A pinned build (SOURCE_COMMIT set) and a `proof` build are diagnostics: they carry `diagnostic`, which publish.sh
    refuses and the index validator does not allow, so a published entry never has it."""
    frag = {
        "stack": "meshtastic-web", "filename": env["FNAME"], "sha256": env["SHA"],
        "size": size, "built_from": env["WEB_COMMIT"],
        "components": {"meshtastic-web": env["WEB_COMMIT"], "meshtastic": env["MTD_PIN"]},
        "lhpc_commit": env["LHPC_COMMIT"], "builder_commit": env.get("BUILDER_COMMIT", "unknown"),
        "target": "aarch64-trixie", "os": "trixie",
        "container_digest": env.get("CONTAINER_DIGEST", "unknown"), "runtime_deps": [],
        # Mandatory: the browser smoke in the runtime-test job; publish needs that job to pass.
        "smoke": {"mode": "mandatory", "result": "passed"}, "extract_to": "runtime-root",
        "channel": env["CHANNEL"], "web_version": env["WEB_VERSION"],
    }
    if env.get("SOURCE_COMMIT") or env.get("PROOF") == "true":
        frag["diagnostic"] = True
    return frag

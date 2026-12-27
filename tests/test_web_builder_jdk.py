"""The steps of `meshtastic-web.sh`. It pins a JDK 21 for the dev build only: upstream's sdk-kmp Gradle
build needs it, while stable republishes the client of upstream's container and needs no toolchain. The
pin is checked like the Node pin (exact release + sha256, exit 4 on a mismatch) before the upstream recipe
runs. The checks read the script text: a real build needs the network."""
from __future__ import annotations

import re
from pathlib import Path

BUILDER = Path(__file__).resolve().parents[1] / "builders" / "meshtastic-web.sh"


def _const(text, name):
    m = re.search(rf"^{name}=(\S+)$", text, re.M)
    assert m, f"{name} is not set at the top level of {BUILDER.name}"
    return m.group(1)


def _channel_blocks(text):
    """The top-level `if [ "$CHANNEL" = dev ]` block split into its dev and stable parts (the dev
    part holds a nested, indented if/else/fi, so only column-0 `else` / `fi` end a part)."""
    m = re.search(r'^if \[ "\$CHANNEL" = dev \]; then\n(.*?)^else\n(.*?)^fi\n', text, re.M | re.S)
    assert m, f"{BUILDER.name} has no top-level dev/stable split"
    return m.group(1), m.group(2)


def test_the_jdk_is_pinned_by_an_exact_release_and_sha256():
    text = BUILDER.read_text()
    assert re.fullmatch(r"21\.\d+\.\d+(\.\d+)?\+\d+", _const(text, "JDK_VERSION"))
    assert re.fullmatch(r"[0-9a-f]{64}", _const(text, "JDK_SHA256"))


def test_the_dev_build_checks_the_jdk_before_the_upstream_recipe():
    dev, _ = _channel_blocks(BUILDER.read_text())
    check = re.search(r'^\s*echo "\$JDK_SHA256  \$WORK/jdk\.tar\.gz" \| sha256sum -c - >/dev/null \|\| \{ .*exit 4; }$', dev, re.M)
    assert check, "the dev build does not verify the JDK tarball's sha256 (exit 4)"
    home = re.search(r"^\s*export JAVA_HOME=/opt/jdk ", dev, re.M)
    assert home, "the dev build does not set JAVA_HOME=/opt/jdk"
    recipe = re.search(r'^\s*\(cd "\$WORK/web" && pnpm install --frozen-lockfile\)(\s+#.*)?$', dev, re.M)
    assert recipe, "the dev build does not run upstream's recipe (pnpm install --frozen-lockfile)"
    assert check.start() < home.start() < recipe.start()


def test_the_stable_build_uses_no_java():
    _, stable = _channel_blocks(BUILDER.read_text())
    assert re.search(r'^\s*registry "blobs/sha256:\$LAYER" ', stable, re.M), "the stable build does not download the client's layer"
    assert not re.search(r"jdk|java", stable, re.I)


def test_the_builder_stops_on_a_wrong_layer_and_on_a_client_with_missing_files():
    """Read in the script's text, as above: each stop stands before the step that would use what it refuses."""
    text = BUILDER.read_text()
    dev, stable = _channel_blocks(text)
    assert not re.search(r"pnpm run package|build\.tar", dev), "the dev build takes upstream's build.tar again"
    order = [r'^  \[\[ "\$LAYER" =~ \^\[0-9a-f\]\{64\}\$ \]\] \|\| \{ .*exit 4; }$', r'^  registry "blobs/sha256:\$LAYER" ',
             r'^  echo "\$LAYER  \$WORK/layer\.tar\.gz" \| sha256sum -c - >/dev/null \|\| \{ .*exit 4; }$', r'^  mkdir "\$WORK/layer" && tar -xzf ',
             r'^  rm -rf "\$CLIENT/output" "\$CLIENT/build\.tar"']
    at = [re.search(step, stable, re.M) for step in order]
    assert all(at) and [m.start() for m in at] == sorted(m.start() for m in at), at
    # The scan's list goes into the stop right behind it; `set -e` ends the build when the scan itself fails.
    stop = re.search(r'''^print\(\*missing_files\(sys\.argv\[1\]\)\)' "\$SERVED"\)"\n\[ -z "\$MISSING" \] \|\| \{ .*exit 5; }$''', text, re.M)
    assert re.search(r"^set -euo pipefail$", text, re.M) and re.search(r"^MISSING=", text, re.M)
    assert stop and stop.start() < text.index("tar --zstd "), "a client with missing files is packed"

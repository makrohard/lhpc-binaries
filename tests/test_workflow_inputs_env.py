"""Actions pastes `${{ ... }}` text into a `run:` script before bash runs it, so a free-text dispatch input with a
quote and `$(...)` ran as shell on the build runner. Inputs now reach scripts only through a step's `env:`.
Plain line scan of the workflow files (CI installs only pytest, no YAML library)."""
import pathlib
import re

WORKFLOWS = pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows"
INPUT = re.compile(r"\$\{\{[^}]*\binputs(\.|\[)")
RUN = re.compile(r"^(\s*)(?:- )?run:\s*(.*)$")


def _scripts(path):
    """Every `run:` script of one workflow file as (line number, text) pairs: the inline text after `run:`, or the
    block under `run: |` up to the first non-empty line indented at or left of the `run:` key."""
    lines = path.read_text().splitlines()
    out, i = [], 0
    while i < len(lines):
        m = RUN.match(lines[i])
        i += 1
        if not m:
            continue
        indent, rest = len(m.group(1)), m.group(2).strip()
        if rest and rest[0] not in "|>":
            out.append((i, rest))
            continue
        while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
            out.append((i + 1, lines[i]))
            i += 1
    return out


def test_no_dispatch_input_is_pasted_into_a_run_script():
    files = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    assert {"build.yml", "publish-waiting.yml", "rollback.yml", "tests.yml"} <= {f.name for f in files}, files
    hits = [f"{f.name}:{n}: {t.strip()}" for f in files for n, t in _scripts(f) if INPUT.search(t)]
    assert hits == [], "dispatch inputs pasted into run: scripts:\n" + "\n".join(hits)
    build = "\n".join(t for _, t in _scripts(WORKFLOWS / "build.yml"))
    assert "bash /builders/build.sh" in build and "bash /builders/runtime-test.sh" in build   # block bodies were read


STEPS = {   # step name start -> {container variable: dispatch input}
    "Build in the target's container": {"STACK": "stack", "SOURCE_COMMIT": "source_commit", "LHPC_REF": "lhpc_ref",
                                        "SMOKE_TEST": "smoke_test", "WEB_CHANNEL": "channel", "TARGET": "target", "PROOF": "proof"},
    "Clean-runtime test": {"STACK": "stack", "SMOKE_TEST": "smoke_test", "TARGET": "target"},
}


def test_the_build_containers_get_the_inputs_from_the_step_env():
    text = (WORKFLOWS / "build.yml").read_text()
    for name, names in STEPS.items():
        m = re.search(r"^      - name: " + re.escape(name) + r".*?(?=^      - |^  \S|\Z)", text, re.S | re.M)
        assert m, f"build.yml has no step {name!r}"
        step = m.group(0)
        for var, inp in names.items():
            assert re.search(rf"^          {var}: \$\{{\{{ github\.event\.inputs\.{inp} \}}\}}$", step, re.M), (name, var)
            assert re.search(rf"^\s+-e {var} \\$", step, re.M), (name, var)

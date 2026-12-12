#!/usr/bin/env python3
"""Cycle 68 negative control: the guard must fail on the failure that shipped.

tests/test_reproducible_build.py can only be trusted if it goes RED when the
thing it guards is removed. A test that always passes measures nothing (cycle
54: a control must fail for its OWN reason).

Mutations, each on a real copy of the tree, each run on the SAME 2-second-safe
baseline:

  M1  release.sh loses `export SOURCE_DATE_EPOCH`      -> "peer ignores mtime" fails
  M2  release.sh loses the normalise step              -> "normalise after build" fails
  M3  the normaliser stops rewriting member mtimes     -> "identical bytes" fails
  M4  the normaliser is made a no-op                   -> "--check is green" fails

Also requires the UNMUTATED copy to pass first: a control that only ever sees
red cannot tell a real guard from a broken test.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
TEST = "tests/test_reproducible_build.py"
NORM = "tools/normalize_sdist.py"

KEEP = ["specpack", "tests", "tools", "examples", "pyproject.toml", "release.sh",
        "MANIFEST.in", "README.md", "LICENSE", "dist", "specs", "GITHUB_README.md",
        "EVIDENCE.md", "fetch_wild_specs.sh", "wild_test.py", "publish_site.sh"]


def copy_tree(dst):
    os.makedirs(dst, exist_ok=True)
    for name in KEEP:
        src = os.path.join(PROJ, name)
        if not os.path.exists(src):
            continue
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(dst, name), symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy2(src, os.path.join(dst, name))
    return dst


def run(tree):
    r = subprocess.run(["/usr/bin/python3", TEST], cwd=tree,
                       capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def failed_names(out):
    m = re.search(r"FAILED: (.*)", out)
    return [x.strip() for x in m.group(1).split(";")] if m else []


def main():
    base = tempfile.mkdtemp(prefix="nc68_")
    tree = copy_tree(os.path.join(base, "clean"))
    rc, out = run(tree)
    print(f"clean copy rc={rc}  {failed_names(out) or 'all checks passed'}")
    if rc != 0:
        print("REFUSING: the guard is red on an untouched tree, so it measures nothing")
        print(out[-1500:])
        return 1

    mutations = []

    # M1: the gate stops exporting the epoch
    def m1(t):
        p = os.path.join(t, "release.sh")
        s = open(p).read()
        assert "export SOURCE_DATE_EPOCH" in s
        open(p, "w").write(s.replace("export SOURCE_DATE_EPOCH", "# removed by M1: export"))
    mutations.append(("M1 gate drops SOURCE_DATE_EPOCH", m1,
                      # Behavioural, not textual: the test builds with the epoch it
                      # reads OUT of release.sh, so removing the export removes the
                      # epoch and the mtime-immunity check itself must go red.
                      "the epoch release.sh exports makes the wheel reproducible"))

    # M2: the gate stops normalising the sdist
    def m2(t):
        p = os.path.join(t, "release.sh")
        s = open(p).read()
        out = []
        for line in s.splitlines():
            if "normalize_sdist.py" in line and not line.strip().startswith("#"):
                continue
            out.append(line)
        open(p, "w").write("\n".join(out) + "\n")
    mutations.append(("M2 gate drops the normalise step", m2,
                      "release.sh normalises the sdist after building it"))

    # M3: the normaliser keeps the tree's mtimes
    def m3(t):
        p = os.path.join(t, NORM)
        s = open(p).read()
        assert "info.mtime = FIXED_MTIME" in s
        open(p, "w").write(s.replace("info.mtime = FIXED_MTIME", "info.mtime = mtime_of(name)"))
        s2 = open(p).read()
        s2 = s2.replace("def normalise(path):",
                        "def mtime_of(name):\n    return 1797054290\n\n\ndef normalise(path):")
        open(p, "w").write(s2)
    mutations.append(("M3 normaliser keeps source mtimes", m3,
                      "two differently-stamped trees normalise to identical bytes"))

    # M4: the normaliser does nothing at all
    def m4(t):
        p = os.path.join(t, NORM)
        s = open(p).read()
        s = s.replace("def normalise(path):",
                      "def normalise(path):\n    return 0  # M4 no-op\n\n\ndef _orig_normalise(path):")
        open(p, "w").write(s)
    mutations.append(("M4 normaliser is a no-op", m4,
                      # A no-op still exits 0 and still reports a bad archive as
                      # bad. The check that OWNS this mutation is the one asking
                      # whether the bytes were rewritten.
                      "normalising actually rewrites the archive"))

    bad = 0
    for name, mutate, expect in mutations:
        t = copy_tree(os.path.join(base, name.split()[0].lower()))
        mutate(t)
        rc, out = run(t)
        names = failed_names(out)
        caught = expect in names
        print(f"\n{name}\n  rc={rc}  failed={names}")
        print(f"  {'CAUGHT (by the expected check)' if caught else 'NOT CAUGHT — control is blind'}")
        if rc == 0 or not caught:
            bad += 1
            print(out[-1200:])

    print(f"\n{len(mutations) - bad}/{len(mutations)} mutations caught by their own check")
    shutil.rmtree(base, ignore_errors=True)
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

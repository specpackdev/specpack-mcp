#!/usr/bin/env python3
"""Negative control for the corpus-recall gate test.

A test that has never failed is not evidence. This reverts each recall fix in a
throwaway copy of the package and requires tests/test_corpus_recall.py to FAIL:

  A. cycle 21 -- `_path_stems` back to the raw, non-lowercased expression, so a
     camelCase path segment can never be matched by its own word.
  B. cycle 22 -- the bare `if score > 0` recall floor, so a fully-covered
     candidate is erased by ranking penalties.

Both mutations together would mask each other's effect, so they are run
separately: the control passes only if the recall test catches BOTH.

Anchors on function/condition text, never on line numbers (cycle 18's lesson).
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def build_mutant(tmp, tag, mutate):
    dst = os.path.join(tmp, tag)
    shutil.copytree(ROOT, dst, ignore=shutil.ignore_patterns(
        "build", "dist", "probe*", "corpus_out", "__pycache__", "*.egg-info",
        "node_modules", "probe_batch", ".gate.lock*"))
    target = os.path.join(dst, "specpack", "mcp_server.py")
    src = open(target).read()

    start = src.index("    def _path_stems(self, path):")
    end = src.index("    # read-style verbs that should not dominate", start)
    legacy_stems = (
        "    def _path_stems(self, path):\n"
        "        return {self._stem(t) for t in re.split(r\"[^A-Za-z0-9]+\", path or \"\")\n"
        "                if t and not t.startswith(\"{\")}\n\n"
    )
    floor_new = "            if score > 0 or fully_covered:"
    floor_old = "            if score > 0:"

    if mutate == "stems":
        if legacy_stems.strip() in src:
            print(f"CONTROL BROKEN[{tag}]: legacy stems already present")
            return None
        src = src[:start] + legacy_stems + src[end:]
    elif mutate == "floor":
        if floor_new not in src:
            print(f"CONTROL BROKEN[{tag}]: recall-floor anchor not found")
            return None
        src = src.replace(floor_new, floor_old, 1)
    else:
        raise AssertionError(mutate)

    open(target, "w").write(src)

    # prove the mutant imports and runs -- a control that cannot build its
    # mutant protects nothing
    r = subprocess.run([sys.executable, "-c",
                        "import sys; sys.path.insert(0, %r); "
                        "import specpack.mcp_server as m; print('import ok')" % dst],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"CONTROL BROKEN[{tag}]: mutant does not import")
        print(r.stdout[-600:], r.stderr[-600:])
        return None
    return dst


def main():
    results = {}
    tmp = tempfile.mkdtemp(prefix="sp_recall_nc_")
    try:
        for mutate in ("stems", "floor"):
            dst = build_mutant(tmp, mutate, mutate)
            if dst is None:
                return 2
            test = os.path.join(dst, "tests", "test_corpus_recall.py")
            r = subprocess.run([sys.executable, test], capture_output=True, text=True,
                               cwd=dst, env={**os.environ, "PYTHONPATH": dst})
            out = r.stdout + r.stderr
            caught = re.findall(r"^FAIL  (.+)$", out, re.M)
            results[mutate] = (r.returncode, caught)
            print(f"--- mutant={mutate}: exit={r.returncode} caught={len(caught)}")
            for c in caught:
                print("    caught:", c[:88])
            if r.returncode == 0 or not caught:
                print(out[-1500:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    ok = all(rc != 0 and c for rc, c in results.values())
    if ok:
        total = sum(len(c) for _rc, c in results.values())
        print(f"\nNEGATIVE CONTROL PASSED ({total} checks catch the mutants)")
        print("  mutating the path stems     -> recall test failed as required")
        print("  mutating the recall floor   -> recall test failed as required")
        return 0
    print("\nNEGATIVE CONTROL FAILED: the recall test did not catch a reverted fix")
    return 1


if __name__ == "__main__":
    sys.exit(main())

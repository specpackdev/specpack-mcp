#!/usr/bin/env python3
"""Negative control for Cycle 21's corpus-search fix.

A test that has never failed is not evidence. This reverts both fixes in a
throwaway copy of the package and requires tests/test_corpus_search.py to fail.

  1. _path_stems -> the old raw, non-lowercased expression
  2. the zero-match hint -> vocabulary() unchecked

Anchors on function/label boundaries, not exact source lines, so refactoring
cannot silently turn the control into a no-op (cycle 18's lesson).
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def main():
    tmp = tempfile.mkdtemp(prefix="sp21nc_")
    try:
        dst = os.path.join(tmp, "pkg")
        shutil.copytree(ROOT, dst, ignore=shutil.ignore_patterns(
            "build", "dist", "probe*", "corpus_out", "__pycache__", "*.egg-info",
            "node_modules", "specs", "probe_batch"))

        target = os.path.join(dst, "specpack", "mcp_server.py")
        src = open(target).read()

        # ---- mutation 1: restore the raw path stems
        start = src.index("    def _path_stems(self, path):")
        end = src.index("    # read-style verbs that should not dominate", start)
        legacy = (
            "    def _path_stems(self, path):\n"
            "        return {self._stem(t) for t in re.split(r\"[^A-Za-z0-9]+\", path or \"\")\n"
            "                if t and not t.startswith(\"{\")}\n\n"
        )
        src = src[:start] + legacy + src[end:]

        # ---- mutation 2: hint no longer verifies its own words
        a = src.index("            usable = []")
        b = src.index("            return {\"total_matches\": 0")
        unchecked = "            usable = self.vocabulary()\n"
        src = src[:b] + unchecked + src[b:]
        # remove the now-orphaned probe loop that sat between a and b
        src = src[:a] + src[a:].replace(unchecked, unchecked, 1)

        # ---- mutation 3 (cycle 22): restore the bare `score > 0` recall floor,
        # so a fully-covered candidate is erased by ranking penalties again.
        # Anchored on the condition text, not a line number.
        floor = "            if score > 0 or fully_covered:"
        if floor not in src:
            print("CONTROL BROKEN: recall-floor anchor not found")
            return 2
        src = src.replace(floor, "            if score > 0:")

        open(target, "w").write(src)

        # prove the mutant actually imports and runs (a control that cannot
        # build its mutant protects nothing)
        r = subprocess.run([sys.executable, "-c",
                            "import sys; sys.path.insert(0, %r); "
                            "import specpack.mcp_server as m; print('import ok')" % dst],
                           capture_output=True, text=True)
        if r.returncode != 0:
            print("CONTROL BROKEN: mutant does not import")
            print(r.stdout[-800:], r.stderr[-800:])
            return 2

        test = os.path.join(dst, "tests", "test_corpus_search.py")
        r = subprocess.run([sys.executable, test], capture_output=True, text=True,
                           cwd=dst, env={**os.environ, "PYTHONPATH": dst})
        out = r.stdout + r.stderr
        caught = re.findall(r"^FAIL  (.+)$", out, re.M)
        print(out[-2500:])
        print("-" * 60)
        print(f"mutant exit={r.returncode}  caught={len(caught)} checks")
        for c in caught:
            print("  caught:", c[:90])
        if r.returncode != 0 and caught:
            print(f"NEGATIVE CONTROL PASSED ({len(caught)} checks catch the mutant)")
            return 0
        print("NEGATIVE CONTROL FAILED: the test did not catch the mutant")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

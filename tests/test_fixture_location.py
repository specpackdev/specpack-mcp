#!/usr/bin/env python3
"""No test may take its fixture from build/.

Cycle 24 found the release gate had been lying: `tests/test_rank.py` and
`tests/test_hint.py` loaded the GitHub/Stripe indexes from `build/`, which is
setuptools' staging directory. Every release starts with
`rm -rf dist build/lib` and `python -m build`, which recreates `build/`, so the
gate deleted its own accuracy fixtures on the run that was meant to prove the
release — and `test_rank.py` printed `SKIP` and continued, so the most important
test in the suite silently stopped running while the gate stayed green.

This check is deliberately structural: it scans the test and tool sources for a
path under `build/`, because the defect was never a wrong assertion — it was a
fixture location that a build step owns.

Also enforces the two halves of the fix:
  1. no source outside build/ output references build/ as an index location;
  2. a missing fixture spec is a hard error, not a skip.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
checks = 0
fails = []


def check(name, cond, detail=""):
    global checks
    checks += 1
    print(("  OK   " if cond else "  FAIL ") + name + (f"  {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


# Files whose whole job is to build an index into build/ are fine; what is
# forbidden is a *test or tool* reading benchmark data from there.
SCAN_DIRS = ["tests", "tools"]
SKIP_PARTS = {"node_modules", "__pycache__", "build", "dist"}

offenders = []
for d in SCAN_DIRS:
    for p in (ROOT / d).rglob("*.py"):
        if SKIP_PARTS & set(p.parts):
            continue
        if p.name == "fixtures.py":
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if re.search(r"""["']build/""", line):
                offenders.append(f"{p.relative_to(ROOT)}:{i}: {stripped[:90]}")

check("no test/tool reads a fixture from build/", not offenders,
      "; ".join(offenders[:4]))

# The builder must refuse to skip. A test that quietly does not run is the bug.
fx = (ROOT / "tests" / "fixtures.py").read_text(encoding="utf-8")
check("fixture builder raises on a missing spec", "raise FileNotFoundError" in fx)
check("fixture builder caches outside the source tree",
      "tempfile.gettempdir()" in fx)

# And the ranker must actually call it for both real specs.
rank = (ROOT / "tests" / "test_rank.py").read_text(encoding="utf-8")
check("ranker builds its fixtures through fixtures.py", "fixtures.index_for" in rank)
check("ranker has no SKIP path for a missing index",
      "SKIP" not in rank.replace("no SKIP path", ""))

print(f"\n{checks - len(fails)}/{checks} checks passed")
if fails:
    print("FAILURES:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("FIXTURE LOCATION VERIFIED")

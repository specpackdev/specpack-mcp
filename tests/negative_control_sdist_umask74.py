#!/usr/bin/env python3
"""Cycle 74: negative control for the sdist's umask independence.

A check that only ever goes green proves nothing. Two mutations, on a shadow
copy of the tool, each restoring a real past state:

  M1  the normaliser copies member modes verbatim (0.1.25's actual code)
      -> three umask builds must stop converging to one hash.
  M2  the normaliser canonicalises to a tidier 0644/0755 instead of the modes
      the published artefact carries
      -> the "published bytes are a normalisation no-op" check must go red,
         because normalising away from published bytes is the cycle-66/71
         defect (a name pointing at bytes that no longer exist).

Run: python3 tests/negative_control_sdist_umask74.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NORM = os.path.join(ROOT, "tools", "normalize_sdist.py")
TEST = os.path.join(ROOT, "tests", "test_sdist_umask.py")
results = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    results.append(ok)


def run_with(tool):
    env = dict(os.environ, SPECPACK_NORM=tool)
    r = subprocess.run([sys.executable, TEST], capture_output=True, text=True, env=env)
    out = r.stdout + r.stderr
    m = re.search(r"(\d+)/(\d+) checks passed", out)
    return r.returncode, out, (m.group(0) if m else "no summary")


src = open(NORM).read()
stage = tempfile.mkdtemp(prefix="nc74_")

print("== baseline: the real normaliser must pass ==")
rc, out, summ = run_with(NORM)
check("unmutated normaliser passes (the positive control)", rc == 0, summ)
if rc != 0:
    print(out[-1200:])

print("\n== M1: modes copied verbatim again (0.1.25's code) ==")
m1 = src.replace("info.mode = stat.S_IMODE(canonical_mode(name, mode, isdir))",
                 "info.mode = mode")
m1 = m1.replace("""            want = canonical_mode(m.name, m.mode, m.isdir())
            # tar stores permission bits only; the type lives in m.type
            if m.mode != stat.S_IMODE(want):
                return False, f"{m.name} mode={oct(m.mode)} want {oct(stat.S_IMODE(want))}"
""", "")
check("M1 mutation applied", m1 != src and "info.mode = mode" in m1)
p1 = os.path.join(stage, "m1.py")
open(p1, "w").write(m1)
rc, out, summ = run_with(p1)
check("M1 caught: umask-dependent modes stop converging", rc != 0, summ)
check("M1 caught by the right check",
      "byte-identical across umasks" in out or "differ (the defect this guards)" in out,
      [l.strip() for l in out.splitlines() if "FAIL" in l][:2])

print("\n== M2: canonical modes tidier than the published ones ==")
m2 = src.replace("CANON_FILE_MODE = 0o664", "CANON_FILE_MODE = 0o644")
m2 = m2.replace("CANON_DIR_MODE = 0o775", "CANON_DIR_MODE = 0o755")
check("M2 mutation applied", m2 != src)
p2 = os.path.join(stage, "m2.py")
open(p2, "w").write(m2)
rc, out, summ = run_with(p2)
check("M2 caught: a tidier canonical value is rejected", rc != 0, summ)
# Cycle 74: the catcher here is the constant check, which states that the
# canonical values ARE the ones the published artefact carries. When the tree is
# ahead of the release there is no published URL to compare against, but the
# constant is still the recorded fact, so the mutation is still caught by name.
check("M2 caught by the right check",
      "canonical file mode is the published" in out,
      [l.strip() for l in out.splitlines() if "FAIL" in l][:2])

print(f"\n{sum(1 for r in results if r)}/{len(results)} checks passed")
if not all(results):
    print("NEGATIVE CONTROL BROKEN:")
    for i, r in enumerate(results, 1):
        if not r:
            print(f"  - check #{i}")
    sys.exit(1)
print("NEGATIVE CONTROL PASSED: each mutation is caught by the check that names it")

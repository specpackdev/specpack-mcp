#!/usr/bin/env python3
"""Cycle 64: the gate-order version scan must be catchable, and must not be
satisfied by prose.

Why this exists. tests/test_gate_order.py went red in the first-ever full run of
release.sh, on render_site.py's own DOCSTRING. The fix made the scan read
program string literals (ast) instead of raw text. A fix like that can fail in
two opposite ways, so both are measured here:

  A. a REAL hardcoded version in code (WHL = "specpack_mcp-0.1.21-...") must
     still be caught      -> the check has not been blinded by the fix
  B. the same literal in a DOCSTRING or a comment must NOT be caught
                          -> the check measures code, not prose (cycle 57 class)

Exit 0 only if every case behaves as stated. The pristine tree must pass first,
otherwise "caught" could mean "broken for an unrelated reason".
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                    # .../projects/specpack
GENESIS = os.path.dirname(os.path.dirname(ROOT))  # .../genesis (render_site.py lives here)
TEST = os.path.join(HERE, "test_gate_order.py")
RENDER = os.path.join(GENESIS, "render_site.py")

CASE_A = 'WHL = "specpack_mcp-0.1.21-py3-none-any.whl"\n'
DOC_EXAMPLE = 'specpack_mcp-0.1.21-py3-none-any.whl'
COMMENT = '# example: specpack_mcp-0.1.21-py3-none-any.whl\n'

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}" + (f"  [{detail}]" if detail else ""))
    else:
        fail += 1
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))


def build_shadow(render_text):
    """A copy of the layout the test expects, with a chosen render_site.py."""
    tmp = tempfile.mkdtemp(prefix="gateorder64_")
    proj = os.path.join(tmp, "projects", "specpack")
    os.makedirs(os.path.join(proj, "tests"))
    for src, dst in ((os.path.join(ROOT, "release.sh"), "release.sh"),
                     (os.path.join(ROOT, "publish_site.sh"), "publish_site.sh"),
                     (TEST, os.path.join("tests", "test_gate_order.py"))):
        shutil.copy2(src, os.path.join(proj, dst))
    with open(os.path.join(tmp, "render_site.py"), "w", encoding="utf-8") as f:
        f.write(render_text)
    return tmp, os.path.join(proj, "tests", "test_gate_order.py")


def run(path):
    p = subprocess.run(["/usr/bin/python3", path], capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


original = open(RENDER, encoding="utf-8").read()

# --- baseline: the pristine renderer must PASS ----------------------------
tmp, t = build_shadow(original)
rc, out = run(t)
check("pristine tree passes (so 'caught' below is not a broken scan)", rc == 0,
      f"rc={rc}")
shutil.rmtree(tmp, ignore_errors=True)

# --- A: real hardcoded version in CODE must be CAUGHT ---------------------
mut_a = original.rstrip("\n") + "\n\n" + CASE_A
tmp, t = build_shadow(mut_a)
rc, out = run(t)
caught = rc != 0 and "0.1.21" in out
check("A. a real version hardcoded in code is CAUGHT", caught, f"rc={rc}")
shutil.rmtree(tmp, ignore_errors=True)

# --- B: the same literal in a DOCSTRING must NOT be caught ----------------
# This is the exact shape that broke the first full gate run. It is already in
# the pristine renderer, so B is proven by the baseline PASS above; assert it
# explicitly so the reason is recorded rather than implied.
check("B. the same literal inside a docstring is NOT caught",
      DOC_EXAMPLE in original and re.search(r'"""Version from the published wheel name',
                                           original) is not None,
      "present in pristine renderer, which passed")

# --- C: a literal in a COMMENT must NOT be caught ------------------------
mut_c = COMMENT + original
tmp, t = build_shadow(mut_c)
rc, out = run(t)
check("C. a literal in a comment is NOT caught", rc == 0, f"rc={rc}")
shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{ok}/{ok + fail} checks passed")
if fail:
    print("GATE ORDER CONTROL BROKEN")
    sys.exit(1)
print("GATE ORDER CONTROL PASSED: code is caught, prose is not")

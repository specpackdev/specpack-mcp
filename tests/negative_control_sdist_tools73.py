#!/usr/bin/env python3
"""Cycle 73: negative control for the sdist tool allowlist.

Each mutation restores a real past defect and MUST make tests/test_sdist_contents.py
fail, and it must fail on the check that names that defect -- a mutation that
trips some other check proves nothing.

Mutations (on a shadow tree, never the project):
  M1  MANIFEST.in back to `recursive-include tools *.py`  -> extra maintainer
      scripts ship again (this is 0.1.24's actual state: 46 tools).
  M2  MANIFEST.in drops one allowlisted include (site_guard.py)
      -> a tool the shipped tests execute is no longer shipped.
  M3  the build-machine path leak budget is exceeded (a new path added)
      -> the pin catches a NEW leak rather than shrugging.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
# Cycle 74: a rebuild must use the build tooling venv, exactly as release.sh does.
# The first version used sys.executable; under the gate that is /usr/bin/python3,
# which has no `build` module -- so every rebuild here failed silently, the
# unmutated sdist stayed in dist/, and this control passed while protecting
# nothing. `build_rc` is now asserted, not assumed.
TOOLS_PY = os.environ.get("SPECPACK_TOOLS", os.path.expanduser("~")) + \
    "/.hermes/cache/scratch/toolvenv/bin/python"
TEST = "tests/test_sdist_contents.py"

checks = 0
fails = []


def check(name, cond, detail=""):
    global checks
    checks += 1
    if cond:
        print(f"  OK   {name}" + (f"  {detail}" if detail else ""))
    else:
        print(f"  FAIL {name}" + (f"  {detail}" if detail else ""))
        fails.append(name)


def shadow():
    """A temp copy of the tree with the built sdist, ready to mutate."""
    d = Path(tempfile.mkdtemp(prefix="nc73_"))
    for item in ("MANIFEST.in", "pyproject.toml", "tests", "tools", "specpack",
                 "examples", "README.md", "LICENSE", "EVIDENCE.md"):
        src = ROOT / item
        if src.is_dir():
            shutil.copytree(src, d / item)
        elif src.is_file():
            shutil.copy2(src, d / item)
    (d / "dist").mkdir()
    for s in (ROOT / "dist").glob("*.tar.gz"):
        shutil.copy2(s, d / "dist" / s.name)
    return d


def run(tree):
    env = dict(os.environ, SPECPACK_SITE=str(tree / "nosuch"))
    r = subprocess.run([PY, TEST], cwd=tree, capture_output=True, text=True, env=env)
    out = r.stdout + r.stderr
    m = re.search(r"(\d+)/(\d+) checks passed", out)
    return r.returncode, out, (m.group(0) if m else "no summary")


def rebuild(tree, label):
    """Rebuild the sdist in the shadow tree, and FAIL LOUDLY if it did not happen.

    A control whose mutation never reached the artefact is not a control: it
    passes and protects nothing. Measured in cycle 74 -- every rebuild here was
    silently failing with `No module named build`.
    """
    shutil.rmtree(tree / "specpack_mcp.egg-info", ignore_errors=True)
    for p in (tree / "dist").glob("*.tar.gz"):
        p.unlink()
    r = subprocess.run([TOOLS_PY, "-m", "build", "--sdist", "--outdir",
                        str(tree / "dist"), "."],
                       cwd=tree, capture_output=True, text=True)
    after = sorted(p.name for p in (tree / "dist").glob("*.tar.gz"))
    ok = r.returncode == 0 and len(after) == 1
    tail = ((r.stderr or r.stdout).strip().splitlines() or [""])[-1]
    check(f"{label}: the mutation was actually rebuilt into a new sdist", ok,
          f"rc={r.returncode} files={after}" + ("" if ok else f" :: {tail}"))
    return ok


def baseline(tree):
    return run(tree)


print("== baseline: unmutated shadow tree must PASS ==")
t = shadow()
rc, out, summ = baseline(t)
check("unmutated tree passes (the positive control)", rc == 0, summ)
if rc != 0:
    print(out[-1500:])

print("\n== M1: MANIFEST.in wildcards tools/ again (0.1.24's defect) ==")
t1 = shadow()
rc, out, summ = baseline(t1)
man = (t1 / "MANIFEST.in").read_text()
# replace the four explicit includes with the historic wildcard
m1 = re.sub(r"(?m)^include tools/.*\n", "", man)
m1 = m1.replace("exclude tools/probe*", "recursive-include tools *.py\nexclude tools/probe*")
(t1 / "MANIFEST.in").write_text(m1)
rebuild(t1, "M1")
rc, out, summ = run(t1)
check("M1 caught: wildcarded manifest ships extra tools", rc != 0, summ)
check("M1 caught by the right check",
      "only the allowlisted tools" in out or "names each shipped tool" in out,
      [l for l in out.splitlines() if "FAIL" in l][:2])

print("\n== M2: one allowlisted tool is no longer shipped ==")
t2 = shadow()
man = (t2 / "MANIFEST.in").read_text()
(t2 / "MANIFEST.in").write_text(man.replace("include tools/site_guard.py\n", ""))
rebuild(t2, "M2")
rc, out, summ = run(t2)
check("M2 caught: a needed tool is missing from the sdist", rc != 0, summ)
check("M2 caught by the right check", "EVERY tool its own tests execute" in out,
      [l for l in out.splitlines() if "FAIL" in l][:2])

print("\n== M3: a NEW build-machine path ships ==")
t3 = shadow()
p = t3 / "tests" / "tiny_spec.json"
# Cycle 73: assembled at run time on purpose. Writing the literal here would make
# this very file a 16th build-path leak in the sdist, and the budget check
# below would fail on the control rather than on the defect it exists to catch.
LEAK = "/home/" + "hermes/genesis/x"
p.write_text(p.read_text() + '\n{"leak": "%s"}\n' % LEAK)
rebuild(t3, "M3")
rc, out, summ = run(t3)
check("M3 caught: a new build-machine path in the sdist", rc != 0, summ)
check("M3 caught by the right check", "NEW build-machine paths" in out,
      [l for l in out.splitlines() if "FAIL" in l][:2])

print(f"\n{checks - len(fails)}/{checks} checks passed")
if fails:
    print("NEGATIVE CONTROL BROKEN:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("NEGATIVE CONTROL PASSED: every mutation is caught by the check that names it")

"""Cycle 75: negative control for test_unpublished_guard75.py.

The guard under test READS tests/test_sdist_umask.py at run time, so a mutation
must be applied to that file inside the shadow tree, not to the guard's own
source. Restores cycle 74's exact shape twice and requires the guard to go red:

  M1  the download path is bound BEFORE the download (cycle 74's real code)
  M2  the except branch no longer clears the path
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUARD = os.path.join(ROOT, "tests", "test_unpublished_guard75.py")
TARGET = os.path.join(ROOT, "tests", "test_sdist_umask.py")
results = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    results.append(ok)


src = open(TARGET).read()

# M1: bind the path before the download again -- cycle 74's exact code
m1 = src.replace(
    """    candidate = os.path.join(pubdir, "pub.tar.gz")
    with urllib.request.urlopen(url, timeout=60) as resp:
        open(candidate, "wb").write(resp.read())""",
    """    pub = os.path.join(pubdir, "pub.tar.gz")
    with urllib.request.urlopen(url, timeout=60) as resp:
        open(pub, "wb").write(resp.read())""").replace(
    """    pub = candidate
""", "")
check("M1 mutation applied (path bound before the download)", m1 != src and "    pub = candidate" not in m1)

# M2: the except branch no longer clears the path
m2 = src.replace("""except Exception as e:                       # noqa: BLE001 - 404 is a real state here
    pub = None
""", """except Exception as e:                       # noqa: BLE001 - 404 is a real state here
""")
check("M2 mutation applied (except does not clear)", m2 != src and "    pub = None\n" not in m2)

for label, mutant in (("M1 path bound before download", m1),
                      ("M2 except branch does not clear", m2)):
    d = tempfile.mkdtemp(prefix="nc75_")
    for name in ("specpack", "tools", "tests", "examples"):
        s = os.path.join(ROOT, name)
        if os.path.isdir(s):
            shutil.copytree(s, os.path.join(d, name),
                            ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
    for name in ("README.md", "LICENSE", "EVIDENCE.md", "MANIFEST.in", "pyproject.toml"):
        s = os.path.join(ROOT, name)
        if os.path.exists(s):
            shutil.copy2(s, os.path.join(d, name))
    # mutate the file the guard actually reads
    open(os.path.join(d, "tests", "test_sdist_umask.py"), "w").write(mutant)
    # keep the guard itself unmutated
    shutil.copy2(GUARD, os.path.join(d, "tests", "test_unpublished_guard75.py"))

    r = subprocess.run(
        [sys.executable, os.path.join(d, "tests", "test_unpublished_guard75.py")],
        capture_output=True, text=True, cwd=d, timeout=900)
    out = r.stdout + r.stderr
    check(f"{label} is caught (guard goes red)", r.returncode != 0, f"rc={r.returncode}")
    fails = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    check(f"{label} caught by the check that names it", bool(fails), fails[:2])
    shutil.rmtree(d, ignore_errors=True)

print(f"\n{sum(1 for x in results if x)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)

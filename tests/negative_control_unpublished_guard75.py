"""Cycle 75: negative control for test_unpublished_guard75.py.

The guard under test READS tests/test_sdist_umask.py at run time, so a mutation
must be applied to that file inside the shadow tree, not to the guard's own
source. Restores cycle 74's exact shape twice and requires the guard to go red:

  M1  the download path is bound BEFORE the download (cycle 74's real code)
  M2  the except branch no longer clears the path
"""
import os
import re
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
# Cycle 79: same lesson as M2 below — this was a literal indented string and it
# stopped applying when the download moved into an `else:` block. Anchor on the
# shape: turn "write to candidate, then publish candidate" into "publish the
# path first, then write to it", whatever the indentation.
m1 = re.sub(
    r"(?P<i>[ \t]*)candidate = os\.path\.join\(pubdir, \"pub\.tar\.gz\"\)\n"
    r"(?P=i)with urllib\.request\.urlopen\(url, timeout=60\) as resp:\n"
    r"(?P=i)    open\(candidate, \"wb\"\)\.write\(resp\.read\(\)\)",
    '\\g<i>pub = os.path.join(pubdir, "pub.tar.gz")\n'
    '\\g<i>with urllib.request.urlopen(url, timeout=60) as resp:\n'
    '\\g<i>    open(pub, "wb").write(resp.read())',
    src, count=1)
m1 = re.sub(r"\n[ \t]*pub = candidate(?=\n)", "", m1, count=1)
check("M1 mutation applied (path bound before the download)",
      m1 != src and "pub = candidate" not in m1
      and "open(pub, \"wb\").write(resp.read())" in m1,
      "the download writes to the published path directly")

# M2: the except branch no longer clears the path
# Cycle 79: this replaced a LITERAL indented string, so it stopped applying the
# moment the except branch moved one level deeper (`SPECPACK_PUB_TARBALL` wrapped
# the download in an `else:`). The control then reported "2/6" with "M2 mutation
# applied" false — i.e. it failed because the code moved, not because a defect
# came back. Mutations must be anchored on what the code MEANS, not on one
# indentation of it: this one drops the `pub = None` line that belongs to the
# except branch, whatever its indent, and asserts that it really went away.
m2 = re.sub(r"(except Exception[^:]*:[^\n]*\n)(\s*pub = None\n)",
            r"\1", src, count=1)
check("M2 mutation applied (except does not clear)",
      m2 != src and not re.search(r"except Exception[^:]*:[^\n]*\n\s*pub = None", m2))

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

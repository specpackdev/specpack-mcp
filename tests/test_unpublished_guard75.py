"""Cycle 75: a guard must REPORT "not published", never crash on it.

Cycle 74's sdist guard bound the download path before the download:

    pub = os.path.join(pubdir, "pub.tar.gz")
    with urllib.request.urlopen(url) as r: open(pub,"wb").write(r.read())

A 404 left `pub` naming a file that was never written, so the very next line
(`sha(pub)`) raised FileNotFoundError and the gate went red with a traceback
instead of the INFO line the author intended. The guard was written FOR the
pre-release state and crashed IN the pre-release state.

This checks the property, not the spelling: in a tree whose version is not
published, importing and running the published-bytes block must exit 0 and must
print the "not published yet" INFO. It does so by pointing the guard at a URL
that cannot resolve, which is the same code path.
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST = os.path.join(ROOT, "tests", "test_sdist_umask.py")
results = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    results.append(ok)


src = open(TEST).read()

# 1. Static half: the path variable may not be bound before the download.
#    Measured on the source, because the runtime half alone would not say where.
block = src[src.index("pub = None"):src.index("if pub:")]
check("the download path is assigned only after the write succeeds",
      "candidate" in block and block.index("write(") < block.index("pub = candidate"),
      "path bound post-download")
check("the except branch clears the path explicitly",
      re.search(r"except Exception[^:]*:[^\n]*\n\s*pub = None", block) is not None,
      "pub=None in except")

# 2. Runtime half: simulate the unpublished state by making the URL 404.
#    A bogus version in a copy of the tree is the real pre-release condition.
WORK = tempfile.mkdtemp(prefix="gu75_")
for name in ("specpack", "tools", "tests", "examples"):
    s = os.path.join(ROOT, name)
    if os.path.isdir(s):
        import shutil
        shutil.copytree(s, os.path.join(WORK, name),
                        ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
for name in ("README.md", "LICENSE", "EVIDENCE.md", "MANIFEST.in"):
    s = os.path.join(ROOT, name)
    if os.path.exists(s):
        import shutil
        shutil.copy2(s, os.path.join(WORK, name))

# a version that certainly does not exist on the host
pyproject = open(os.path.join(ROOT, "pyproject.toml")).read()
bogus = pyproject.replace(
    re.search(r'^version = "(.*)"', pyproject, re.M).group(0),
    'version = "0.0.9999"', 1)
open(os.path.join(WORK, "pyproject.toml"), "w").write(bogus)

# read first, then write -- `open(w).write(open(r).read())` truncates the file
# before the read and yields an empty string, which is what broke this check.
init_path = os.path.join(WORK, "specpack", "__init__.py")
init_src = open(init_path).read()
ver_line = re.search(r'__version__ = "(.*)"', init_src).group(0)
open(init_path, "w").write(init_src.replace(ver_line, '__version__ = "0.0.9999"'))

r = subprocess.run([sys.executable, os.path.join(WORK, "tests", "test_sdist_umask.py")],
                   capture_output=True, text=True, cwd=WORK, timeout=900)
out = r.stdout + r.stderr

check("an unpublished version exits 0 (no traceback)",
      r.returncode == 0, f"rc={r.returncode}")
check("no FileNotFoundError reaches the reader",
      "FileNotFoundError" not in out and "Traceback" not in out,
      [l for l in out.splitlines() if "Error" in l][:1])
check("the unpublished state is reported as INFO",
      "is not published yet" in out,
      [l.strip() for l in out.splitlines() if "INFO" in l and "published" in l][:1])

print(f"\n{sum(1 for x in results if x)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)

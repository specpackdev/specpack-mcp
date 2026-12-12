#!/usr/bin/env python3
"""Negative control for tests/test_published_bytes_immutable.py.

The guard's job: refuse to publish different bytes under an unchanged version.
It can only be trusted if it goes RED on the failure that actually happened and
GREEN when the version is bumped (that is the legitimate escape hatch).

Cases, each on a real copy of the tree against a fake published directory:

  C1  published tree has this version, dist/ differs  -> RED (the incident)
  C2  published tree has this version, dist/ matches  -> GREEN
  C3  published tree does NOT have this version       -> GREEN + announces it
  C4  dist/ missing the artefact entirely             -> RED
  C5  the 0.0.0 alias drifted from the versioned whl  -> RED

C2 matters most: a guard that only ever says NO would pass C1 while blocking
every honest release.
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJ = HERE.parent
TEST = "tests/test_published_bytes_immutable.py"

KEEP = ["tests", "tools", "specpack", "pyproject.toml", "dist", "MANIFEST.in",
        "examples", "README.md", "LICENSE", "release.sh"]


def copy_tree(dst):
    for name in KEEP:
        src = PROJ / name
        if not src.exists():
            continue
        target = Path(dst) / name
        if src.is_dir():
            shutil.copytree(src, target, symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy2(src, target)
    return Path(dst)


def version(tree):
    m = re.search(r'^version\s*=\s*"([^"]+)"', (tree / "pyproject.toml").read_text(), re.M)
    return m.group(1)


def run(tree, site):
    """`site` is a tree root; the guard appends /downloads itself."""
    env = dict(os.environ)
    env["SPECPACK_SITE"] = str(site)
    r = subprocess.run(["/usr/bin/python3", TEST], cwd=tree, env=env,
                       capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def main():
    base = Path(tempfile.mkdtemp(prefix="nc_immut_"))
    tree = copy_tree(base / "tree")
    v = version(tree)
    whl = f"specpack_mcp-{v}-py3-none-any.whl"
    sdist = f"specpack_mcp-{v}.tar.gz"

    if not (tree / "dist" / whl).exists():
        print(f"REFUSING: dist/{whl} absent, cannot exercise the guard")
        return 1

    cases = []

    def site(name):
        """A site ROOT (the guard appends /downloads) with a downloads/ dir."""
        root = base / name
        (root / "downloads").mkdir(parents=True)
        return root

    # C1: host has this version with DIFFERENT bytes (the real incident)
    s1 = site("site1")
    (s1 / "downloads" / whl).write_bytes(b"different bytes entirely")
    (s1 / "downloads" / sdist).write_bytes(b"different sdist entirely")
    cases.append(("C1 published version, dist differs -> RED", s1, "red",
                  "reproduces the published bytes"))

    # C2: host has this version with the SAME bytes -> must be green
    s2 = site("site2")
    shutil.copy2(tree / "dist" / whl, s2 / "downloads" / whl)
    shutil.copy2(tree / "dist" / sdist, s2 / "downloads" / sdist)
    shutil.copy2(tree / "dist" / whl, s2 / "downloads" / "specpack_mcp-0.0.0-py3-none-any.whl")
    cases.append(("C2 published version, dist matches -> GREEN", s2, "green", ""))

    # C3: host has only an older version -> green and announced
    s3 = site("site3")
    (s3 / "downloads" / "specpack_mcp-0.0.1-py3-none-any.whl").write_bytes(b"old release")
    cases.append(("C3 version not published yet -> GREEN + announced", s3, "green",
                  "not published yet"))

    # C4: dist/ missing the artefact
    tree4 = copy_tree(base / "tree4")
    (tree4 / "dist" / whl).unlink()
    cases.append(("C4 dist/ lacks the artefact -> RED", s2, "red", "missing from dist/"))

    # C5: alias drifted from the versioned wheel
    s5 = site("site5")
    shutil.copy2(tree / "dist" / whl, s5 / "downloads" / whl)
    shutil.copy2(tree / "dist" / sdist, s5 / "downloads" / sdist)
    (s5 / "downloads" / "specpack_mcp-0.0.0-py3-none-any.whl").write_bytes(b"alias drifted")
    cases.append(("C5 alias differs from the versioned wheel -> RED", s5, "red",
                  "alias still equals"))

    # C6: the published tree is absent entirely -> must NOT be green
    s6 = base / "site6"
    s6.mkdir(parents=True)
    cases.append(("C6 no published tree at all -> RED", s6, "red", "published tree exists"))

    bad = 0
    for name, sroot, expect, needle in cases:
        t = tree4 if name.startswith("C4") else tree
        rc, out = run(t, sroot)
        got = "green" if rc == 0 else "red"
        ok = got == expect and (needle in out)
        print(f"\n{name}\n  rc={rc} expected={expect} got={got}"
              f"  {'CAUGHT' if ok else 'WRONG'}")
        if not ok:
            bad += 1
            print(out[-900:])

    print(f"\n{len(cases) - bad}/{len(cases)} cases behave as required")
    shutil.rmtree(base, ignore_errors=True)
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

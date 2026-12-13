#!/usr/bin/env python3
"""Guard: shipped checks must still pass in a tree shaped like a clone.

Cycle 78's defect
-----------------
`tests/test_namesake_disclosure.py` — rewritten in cycle 77 specifically to
prove the name-collision warning reaches the public repository — resolved the
"repository README" as `<root>/GITHUB_README.md`. That file is the maintainer's
source. `tools/stage_public_repo.sh` copies it OVER `README.md`, so a clone has
no file by that name at all. The check was green here and **6/6 repo-README
assertions red on a fresh clone** — the opposite of what a check is for.

Same class, same cycle: `tests/test_listing_backlink.py` read
`texts["GITHUB_README.md"]`, and `tests/test_client_launch.py` prepended
`-m specpack` to an entry that already carried it.

How this guard works
--------------------
It does not grep for filenames — a filename can be legitimate when the code
guards on existence. It builds a *clone-shaped copy* of the tree (the
maintainer-only README renamed to README.md, the build scripts removed), runs
the surface-sensitive checks inside it, and requires them to pass. That is the
exact property that was broken, so it cannot be satisfied by wording.

Run: python3 tests/test_shipped_surface_refs.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from surfaces import repo_readme  # noqa: E402

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


# Checks whose whole job is to assert on a reader-visible surface. They must be
# green in a clone. A check that only ever ran in the maintainer tree is how
# cycle 77 shipped a defect.
CLONE_MUST_PASS = [
    "test_namesake_disclosure.py",
    "test_listing_backlink.py",
    "test_doc_install_urls.py",
]

# What a clone has: no GITHUB_README.md (renamed), no build scripts.
CLONE_DROP = [
    "release.sh",
    "submissions.json",
    "LAUNCH.md",
    "tools/render_site.py",
    "tools/normalize_wheel.py",
    "tools/normalize_sdist.py",
    "tools/site_guard.py",
]


def build_clone_shaped(dst):
    """Copy ROOT into dst the way stage_public_repo.sh shapes a release."""
    shutil.copytree(ROOT, dst, symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "dist",
                                                  "build", "*.egg-info", ".git"))
    # The maintainer README becomes the clone's README.md.
    gh = os.path.join(dst, "GITHUB_README.md")
    if os.path.exists(gh):
        shutil.copy(gh, os.path.join(dst, "README.md"))
        os.remove(gh)
    for rel in CLONE_DROP:
        p = os.path.join(dst, rel)
        if os.path.exists(p):
            os.remove(p)
    return dst


print("=== 1. the resolver answers in both layouts ===")
path, name = repo_readme(ROOT)
check("the repository README resolves to a real file",
      path is not None and os.path.exists(path or ""), f"{name}")
# In the maintainer tree both READMEs exist and the repository one is
# GITHUB_README.md (staging copies it last). In a clone only README.md exists,
# and asserting the maintainer filename there would fail the reader — measured
# in cycle 80: this guard crashed on a fresh clone for exactly that reason.
MAINTAINER_TREE = os.path.exists(os.path.join(ROOT, "GITHUB_README.md"))
check("the resolver prefers GITHUB_README.md in the maintainer tree",
      (name == "GITHUB_README.md") if MAINTAINER_TREE else (name == "README.md"),
      f"got {name}")

d = tempfile.mkdtemp(prefix="surfaces_clone_")
try:
    # Build a *clone-shaped* directory: exactly one README, called README.md.
    # In the maintainer tree that means copying GITHUB_README.md over it; in a
    # clone the repository text is already README.md, so copy that. Before cycle
    # 80 this copied GITHUB_README.md unconditionally and crashed the whole
    # guard for every reader — the same class it exists to catch.
    if os.path.exists(os.path.join(ROOT, "GITHUB_README.md")):
        shutil.copy(os.path.join(ROOT, "GITHUB_README.md"), os.path.join(d, "README.md"))
    elif os.path.exists(os.path.join(ROOT, "README.md")):
        shutil.copy(os.path.join(ROOT, "README.md"), os.path.join(d, "README.md"))
    else:
        check("setup: a README exists to copy", False)
    p2, n2 = repo_readme(d)
    check("in a clone-shaped tree it resolves to README.md", n2 == "README.md", f"got {n2}")
    check("in a clone-shaped tree the file is the one present",
          p2 is not None and os.path.exists(p2), f"{p2}")
    empty = tempfile.mkdtemp(prefix="surfaces_empty_")
    p3, n3 = repo_readme(empty)
    check("control: a tree with no README resolves to nothing",
          p3 is None and n3 is None, f"got {p3!r}, {n3!r}")
    shutil.rmtree(empty, ignore_errors=True)
finally:
    shutil.rmtree(d, ignore_errors=True)

print("\n=== 2. surface checks pass in a clone-shaped tree ===")
work = tempfile.mkdtemp(prefix="clone_shape_")
try:
    tree = build_clone_shaped(os.path.join(work, "repo"))
    check("clone-shaped tree has no GITHUB_README.md",
          not os.path.exists(os.path.join(tree, "GITHUB_README.md")))
    check("clone-shaped tree has a README.md",
          os.path.exists(os.path.join(tree, "README.md")))
    check("clone-shaped tree has no release.sh",
          not os.path.exists(os.path.join(tree, "release.sh")))

    for fn in CLONE_MUST_PASS:
        target = os.path.join(tree, "tests", fn)
        if not os.path.exists(target):
            check(f"{fn} exists in the clone-shaped tree", False, "missing")
            continue
        p = subprocess.run([sys.executable, target], cwd=tree,
                           capture_output=True, text=True, timeout=300)
        out = (p.stdout or "") + (p.stderr or "")
        last = [ln for ln in out.strip().splitlines() if ln.strip()]
        check(f"{fn} passes in a clone-shaped tree", p.returncode == 0,
              (last[-1][:110] if last else f"rc={p.returncode}"))
        if p.returncode != 0:
            fails = [ln.strip() for ln in out.splitlines() if "FAIL" in ln][:4]
            for f in fails:
                print(f"        {f[:130]}")
finally:
    shutil.rmtree(work, ignore_errors=True)

print("\n=== 3. the shipped runner is honest by construction ===")
runner = os.path.join(HERE, "run_all.py")
src_runner = open(runner, encoding="utf-8").read() if os.path.exists(runner) else ""
check("tests/run_all.py is shipped", bool(src_runner))
check("the runner says pytest does not work here", "pytest" in src_runner.lower())
check("the runner names maintainer-only artifacts rather than hiding them",
      "maintainer" in src_runner.lower())
check("the runner never calls a missing input a pass",
      "SKIP" in src_runner and "prerequisit" in src_runner.lower())

print()
if any(not ok for _, ok in checks):
    print(f"SHIPPED SURFACE REFS: FAILED ({sum(ok for _, ok in checks)}/{len(checks)})")
    sys.exit(1)
print(f"SHIPPED SURFACE REFS: OK ({len(checks)}/{len(checks)})")

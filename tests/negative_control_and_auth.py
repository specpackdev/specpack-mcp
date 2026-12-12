#!/usr/bin/env python3
"""Cycle 53 negative control: restore each half of the AND-list fix, one at a
time, in a SHADOW COPY of the package, and require the new test to fail.

Why a shadow copy rather than editing the tree: `python -m` puts the current
directory first in sys.path, so a "restored" file inside the real tree would
not even be imported. Cycle 46 shipped a control that passed on broken code for
exactly this reason.

The first requirement, as in cycles 48-52, is that the UNPATCHED copy PASSES.
A control that fails for its own reasons proves nothing.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
TEST = "tests/test_and_auth.py"


def build_shadow():
    tmp = tempfile.mkdtemp(prefix="nc53_")
    shutil.copytree(os.path.join(HERE, "specpack"), os.path.join(tmp, "specpack"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    os.makedirs(os.path.join(tmp, "tests"), exist_ok=True)
    shutil.copy(os.path.join(HERE, TEST), os.path.join(tmp, "tests", "test_and_auth.py"))
    return tmp


def read(root, rel):
    with open(os.path.join(root, rel)) as f:
        return f.read()


def write(root, rel, text):
    with open(os.path.join(root, rel), "w") as f:
        f.write(text)


def run(root):
    r = subprocess.run([PY, os.path.join(root, TEST)], capture_output=True,
                       text=True, cwd=root, timeout=300)
    fails = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
    return r.returncode, fails, r.stdout


MS = os.path.join("specpack", "mcp_server.py")

# Mutation 1: return on the first satisfiable scheme (the shipped defect).
M1_OLD = """        h2 = dict(headers)
        q2 = dict(q)
        placed_all = True
        for name, s, cred in plan:
            if not _place(name, s, h2, q2, cred, used):
                placed_all = False
                partial.append((names, [(name, "credential does not fit this scheme")]))
                break"""
M1_NEW = """        h2 = dict(headers)
        q2 = dict(q)
        placed_all = True
        for name, s, cred in plan:
            _place(name, s, h2, q2, cred, used)
            break          # MUTANT: first scheme only, as before 0.1.18
        h2 = dict(headers)
        q2 = dict(q)
        for name, s, cred in plan[:1]:
            _place(name, s, h2, q2, cred, used)"""

# Mutation 2: the generic token may be spent by any number of schemes.
M2_OLD = """        owner = used.get("SPECPACK_TOKEN")
        if owner is None:
            used["SPECPACK_TOKEN"] = name
            return token.strip()
        if owner == name:
            return token.strip()"""
M2_NEW = """        used["SPECPACK_TOKEN"] = name
        return token.strip()"""

# Mutation 3: the root default is restated per operation (cost regression), and
# an AND-list is flattened into adjacent alternatives on the way out.
M3_OLD = """        return [list(a) for a in sec.get("alts") or []]"""
M3_NEW = """        return [list(a)[:1] for a in sec.get("alts") or []]   # MUTANT: AND -> first only"""

# Mutation 4: per-scheme env var not consulted (only the global token).
M4_OLD = """    var = _auth_slot(name, s)
    val = os.environ.get(var)
    if val and val.strip():
        return val.strip()"""
M4_NEW = """    val = None                     # MUTANT: per-scheme slot ignored"""

# Mutation 5: refuse an unauthenticated call (the regression this cycle caused
# and the live-call test caught — it would break every public endpoint of a
# spec that declares a document-level default).
M5_OLD = """    if not _any_credential(alts, schemes):"""
M5_NEW = """    if True:                       # MUTANT: refuse when nothing is configured"""


def apply(root, old, new):
    src = read(root, MS)
    if old not in src:
        raise RuntimeError("anchor not found in mcp_server.py:\n" + old[:120])
    write(root, MS, src.replace(old, new, 1))


def main():
    problems = []

    base = build_shadow()
    rc, fails, out = run(base)
    if rc != 0:
        print("NEGATIVE CONTROL BROKEN: the unpatched shadow copy fails the test")
        print(out[-2000:])
        return 1
    print(f"baseline: shadow copy passes the test (rc=0, {len(fails)} FAIL lines)")
    shutil.rmtree(base, ignore_errors=True)

    mutants = [
        ("M1 requirement satisfied by its first scheme only (0.1.17 behavior)",
         M1_OLD, M1_NEW),
        ("M2 one generic token may satisfy two different schemes",
         M2_OLD, M2_NEW),
        ("M3 describe reports an AND-list as its first scheme only",
         M3_OLD, M3_NEW),
        ("M4 per-scheme environment slot ignored",
         M4_OLD, M4_NEW),
        ("M5 unauthenticated call refused (public endpoint under a security root)",
         M5_OLD, M5_NEW),
    ]

    caught = 0
    for label, old, new in mutants:
        root = build_shadow()
        try:
            apply(root, old, new)
            rc, fails, out = run(root)
            if rc != 0 and fails:
                caught += 1
                print(f"CAUGHT  {label}: {len(fails)} failing check(s)")
                for f in fails[:4]:
                    print(f"          {f[:150]}")
            else:
                problems.append(label)
                print(f"MISSED  {label}: the test still passes on the mutant")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    print()
    print(f"mutations caught: {caught}/{len(mutants)}")
    if problems:
        print("NOT CAUGHT:", problems)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

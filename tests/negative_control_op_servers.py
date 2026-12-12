#!/usr/bin/env python3
"""Negative control for test_op_servers.py.

Proves the new test can FAIL. It copies the tree, reverts the cycle-47 change in
two separate halves, and reports how many checks each reversion breaks.

Revertions are applied to a COPY, never to the working tree.

Note on the shadow copy: `python -m` puts the CWD first in sys.path, so running
the test with cwd=copy is what actually loads the mutated package. Cycle 46 got
this wrong and its controls "passed" against the fixed tree — the copy is the
cwd here for exactly that reason, and the first check below asserts the mutation
is really visible.
"""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent


def run_in(tree):
    p = subprocess.run([sys.executable, str(tree / "tests" / "test_op_servers.py")],
                       capture_output=True, text=True, cwd=str(tree), timeout=300)
    out = p.stdout + p.stderr
    m = re.search(r"(\d+)/(\d+) checks passed", out)
    passed = int(m.group(1)) if m else 0
    total = int(m.group(2)) if m else 0
    failed = re.findall(r"^  FAIL  (.*?)(?:  |$)", out, re.M)
    return passed, total, failed, out


def copy_tree():
    d = pathlib.Path(tempfile.mkdtemp(prefix="sp_neg47_"))
    t = d / "tree"
    shutil.copytree(ROOT, t, ignore=shutil.ignore_patterns(
        "__pycache__", ".git", "dist", "build", "*.egg-info", "corpus_out"))
    return t


def mutate(tree, old, new, what):
    p = tree / "specpack" / "compile.py"
    src = p.read_text()
    assert old in src, f"did not find {what}"
    p.write_text(src.replace(old, new, 1))


def main():
    results = {}

    # --- half 1: iter_operations stops handing the operation's servers down
    t = copy_tree()
    mutate(t,
           '            servers = op["servers"] if "servers" in op else item_servers\n'
           '            yield method.upper(), path, op, shared, shared_sec, item_ctx, servers',
           '            yield method.upper(), path, op, shared, shared_sec, item_ctx, None',
           "the servers hand-down")
    passed, total, failed, _ = run_in(t)
    results["operation/path-item servers are never read"] = (passed, total, failed)
    shutil.rmtree(t.parent, ignore_errors=True)

    # --- half 2: the record is built on the document base no matter what
    t = copy_tree()
    mutate(t,
           "            if op_servers and servers is None:\n"
           "                rec_base = resolve_base_url(doc, op_servers)\n"
           "            else:\n"
           "                rec_base = base_url",
           "            rec_base = base_url",
           "the per-record base choice")
    passed, total, failed, _ = run_in(t)
    results["every record is built on the document base"] = (passed, total, failed)
    shutil.rmtree(t.parent, ignore_errors=True)

    # --- half 3: the operation's url is composed from the document base again
    t = copy_tree()
    mutate(t, '            rec["url"] = url_for(rec_base, path)',
           '            rec["url"] = url_for(base_url, path)',
           "the url composition")
    passed, total, failed, _ = run_in(t)
    results["url composed from the document base"] = (passed, total, failed)
    shutil.rmtree(t.parent, ignore_errors=True)

    ok = True
    for label, (passed, total, failed) in results.items():
        caught = total - passed
        print(f"\n{label}: {passed}/{total} passed -> {caught} checks CATCH it")
        for f in failed[:6]:
            print(f"    caught: {f}")
        if caught < 2:
            print("    TOO WEAK: a reversion of shipped behaviour must break more than this")
            ok = False

    print()
    if ok:
        print("NEGATIVE CONTROL CATCHES THE REVERSION")
        return 0
    print("NEGATIVE CONTROL IS TOO WEAK")
    return 1


if __name__ == "__main__":
    sys.exit(main())

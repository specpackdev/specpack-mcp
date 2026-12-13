#!/usr/bin/env python3
"""Negative control for test_query_styles.py.

Proves the new test can FAIL. It copies the tree, reverts the cycle-40 halves one
at a time, and reports how many of the 24 checks each reversion breaks. A test
that has never failed is not evidence (cycles 14, 35).

Revertions are applied to a COPY, never to the working tree.
"""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent


def run_in(tree):
    p = subprocess.run([sys.executable, str(tree / "tests" / "test_query_styles.py")],
                       capture_output=True, text=True, cwd=str(tree), timeout=300)
    out = p.stdout + p.stderr
    m = re.search(r"(\d+)/(\d+) checks passed", out)
    passed = int(m.group(1)) if m else 0
    total = int(m.group(2)) if m else 0
    failed = re.findall(r"^  FAIL  (.*?)(?:  |$)", out, re.M)
    return passed, total, failed, out


def copy_tree():
    d = pathlib.Path(tempfile.mkdtemp(prefix="sp_neg40_"))
    t = d / "tree"
    shutil.copytree(ROOT, t, ignore=shutil.ignore_patterns(
        "__pycache__", ".git", "dist", "build", "*.egg-info", "corpus_out"))
    return t


def main():
    results = {}

    # --- half 1: the index no longer loads the declared styles at all
    t = copy_tree()
    p = t / "specpack" / "mcp_server.py"
    src = p.read_text()
    src2 = src.replace(
        'qs, note = _encode_query(q, index.query_styles.get(rec["id"]))',
        'qs, note = _encode_query(q)')
    assert src2 != src, "did not find the call site"
    p.write_text(src2)
    passed, total, failed, _ = run_in(t)
    results["index styles not passed to the encoder"] = (passed, total, failed)
    shutil.rmtree(t.parent, ignore_errors=True)

    # --- half 2: the encoder ignores the styles it is given
    t = copy_tree()
    p = t / "specpack" / "mcp_server.py"
    src = p.read_text()
    src2 = src.replace("    styles = styles or {}\n", "    styles = {}\n", 1)
    assert src2 != src, "did not find the styles default"
    p.write_text(src2)
    passed, total, failed, _ = run_in(t)
    results["encoder ignores declared styles"] = (passed, total, failed)
    shutil.rmtree(t.parent, ignore_errors=True)

    # --- half 3: compile stops writing the side table
    t = copy_tree()
    p = t / "specpack" / "compile.py"
    src = p.read_text()
    src2 = src.replace("            if q_enc:\n                qstyles[rec[\"id\"]] = q_enc",
                       "            if False:\n                qstyles[rec[\"id\"]] = q_enc")
    assert src2 != src, "did not find the qstyles write"
    p.write_text(src2)
    passed, total, failed, _ = run_in(t)
    results["compile records no styles"] = (passed, total, failed)
    shutil.rmtree(t.parent, ignore_errors=True)

    ok = True
    for label, (passed, total, failed) in results.items():
        caught = total - passed
        print(f"\n{label}: {passed}/{total} passed -> {caught} checks CATCH it")
        for f in failed[:6]:
            print(f"    caught: {f}")
        if caught < 3:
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

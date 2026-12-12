#!/usr/bin/env python3
"""Compiling the same spec twice must produce byte-identical indexes.

This is a release-gate check, not a nicety: the landing page publishes SHA256
hashes of the artifacts and the index is the thing the MCP server serves. A
non-deterministic compile means two users compiling the same official spec get
different bytes, and no published hash of an index can ever be trusted.

History: this was broken. HTTP_METHODS was a `set`, and Python randomises string
hash order per process, so operations.jsonl came out in a different order on
every run. Three runs of the same spec produced three different hashes. Fixed by
making the method order an explicit tuple; this test is the guard.

Run: python3 tests/test_determinism.py
"""
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SPEC = ROOT / "specs" / "stripe.json"


def compile_once(out_dir):
    r = subprocess.run([sys.executable, "-m", "specpack.compile", str(SPEC),
                        "-o", str(out_dir)],
                       capture_output=True, text=True, cwd=str(ROOT))
    if r.returncode != 0:
        return None, r.stderr
    ops = (Path(out_dir) / "operations.jsonl").read_bytes()
    man = (Path(out_dir) / "manifest.json").read_bytes()
    return (hashlib.sha256(ops).hexdigest(), hashlib.sha256(man).hexdigest()), ""


def main():
    if not SPEC.exists():
        print(f"SKIP: no spec at {SPEC}")
        return 0
    results = []
    with tempfile.TemporaryDirectory() as td:
        for n in range(3):
            h, err = compile_once(Path(td) / f"run{n}")
            if h is None:
                print(f"FAIL  compile failed on run {n}: {err.strip()[-200:]}")
                return 1
            results.append(h)

    ops_hashes = [r[0] for r in results]
    man_hashes = [r[1] for r in results]
    ok_ops = len(set(ops_hashes)) == 1
    ok_man = len(set(man_hashes)) == 1
    print(f"{'PASS' if ok_ops else 'FAIL'}  operations.jsonl identical across 3 compiles "
          f"({ops_hashes[0][:16]})")
    print(f"{'PASS' if ok_man else 'FAIL'}  manifest.json identical across 3 compiles "
          f"({man_hashes[0][:16]})")
    if not (ok_ops and ok_man):
        print(f"  hashes seen: ops={[h[:8] for h in ops_hashes]} "
              f"man={[h[:8] for h in man_hashes]}")
        return 1
    print("\nDETERMINISTIC COMPILE VERIFIED")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Negative control for the timeout/retry test.

A test that has never failed is not evidence. This copies the package, reverts
the cycle-35 transport work (hardcoded 60s read timeout, no retry, opaque
`request failed: <repr>` payload, no short-body detection), and requires
`tests/test_timeout_retry.py` to CATCH it. The test is run with the same
environment the gate uses.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

MUTATIONS = [
    # back to the fixed 60s read timeout
    ('            with opener.open(req, timeout=CALL_TIMEOUT) as r:',
     '            with opener.open(req, timeout=60) as r:'),
    # back to a single attempt: the retry loop becomes one pass
    ('        for n in range(RETRY_ATTEMPTS + 1):',
     '        for n in range(1):'),
    # back to the opaque transport error payload
    ('            reason, status = _classify_transport(exc)',
     '            reason, status = f"{type(exc).__name__}: {exc!r}", "other"'),
    # back to no short-body detection
    ('            if short > 0:',
     '            if False:'),
    # back to never recording attempts
    ('            attempts.append(res.get("out", {}).get("status") or "transport")',
     '            attempts.append("x")'),
]


def main():
    tmp = tempfile.mkdtemp(prefix="nc_timeout_")
    pkg = os.path.join(tmp, "specpack")
    shutil.copytree(os.path.join(ROOT, "specpack"), pkg,
                    ignore=shutil.ignore_patterns("__pycache__"))
    src_path = os.path.join(pkg, "mcp_server.py")
    src = open(src_path, encoding="utf-8").read()

    applied = 0
    for old, new in MUTATIONS:
        if old not in src:
            print(f"CONTROL BROKEN: anchor not found -> {old.strip()[:70]}")
            return 2
        src = src.replace(old, new, 1)
        applied += 1
    open(src_path, "w", encoding="utf-8").write(src)
    print(f"mutant built: {applied} reverts applied to mcp_server.py")

    # The test resolves its package root from SPECPACK_ROOT, so it imports the
    # MUTANT — without this the test imports the pristine tree and passes on
    # deliberately broken code, which is a control that protects nothing.
    test = os.path.join(ROOT, "tests", "test_timeout_retry.py")
    env = dict(os.environ, PYTHONPATH=tmp, SPECPACK_ROOT=tmp,
               SPECPACK_ALLOW_CALLS="1",
               SPECPACK_TIMEOUT="1.5", SPECPACK_RETRY_ATTEMPTS="2",
               SPECPACK_RETRY_BACKOFF="0.05")
    proc = subprocess.run([PY, test], capture_output=True, text=True,
                          cwd=tmp, env=env, timeout=300)
    out = proc.stdout + proc.stderr
    fails = [ln.strip() for ln in out.splitlines() if "[FAIL]" in ln]
    print(f"mutant run: exit={proc.returncode}, failing checks={len(fails)}")
    for ln in fails[:12]:
        print("   ", ln)
    if not fails:
        # A test that passes on deliberately broken code protects nothing.
        tail = out.strip().splitlines()[-6:]
        print("CONTROL FAILED: the test passed on the mutant")
        for ln in tail:
            print("   ", ln)
        return 1

    # The mutant must break the file it claims to break, not crash on import.
    if "Traceback" in out and "Traceback" not in "".join(fails):
        print("WARNING: the mutant also raised a traceback; inspect before trusting")

    print(f"NEGATIVE CONTROL PASSED — {len(fails)} checks catch the reverted behaviour")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

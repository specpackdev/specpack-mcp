#!/usr/bin/env python3
"""Negative control: the describe-auth test must FAIL when the field is removed.

A test that has never failed is not evidence. This copies the package to a
throwaway dir, reverts `_describe_payload` to the cycle-19 shape (no per-
operation `auth`), installs nothing, and runs the test against the copy. The
test must fail, and on the checks that are about the field.
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
tmp = tempfile.mkdtemp()
pkg = pathlib.Path(tmp) / "specpack"
shutil.copytree(ROOT / "specpack", pkg)
shutil.copytree(ROOT / "tests", pathlib.Path(tmp) / "tests")

src = (pkg / "mcp_server.py").read_text()
# Anchor on the payload function's tail, not on a line that a future refactor
# may move: remove the whole `auth` emit block.
start = src.index('    # Which credential THIS operation actually needs.')
end = src.index('    return out', start)
mutant = src[:start] + src[end:]
if mutant == src:
    print("FATAL: mutation did not apply")
    sys.exit(1)
(pkg / "mcp_server.py").write_text(mutant)

env = dict(os.environ)
env["PYTHONPATH"] = tmp
r = subprocess.run([sys.executable, str(pathlib.Path(tmp) / "tests" / "test_describe_auth.py")],
                   capture_output=True, text=True, env=env, cwd=tmp)
out = r.stdout
print(out[-1200:])
if r.returncode == 0:
    print("FATAL: the test passed on the mutant — it protects nothing")
    sys.exit(1)
failed = out.count("FAIL ")
print(f"NEGATIVE CONTROL PASSED: {failed} checks caught the mutant")

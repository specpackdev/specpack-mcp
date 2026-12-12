#!/usr/bin/env python3
"""Negative control: the redirect test must FAIL on the pre-cycle-34 code.

Cycle 34's fix is `_NoCrossOriginCredential`, installed via an explicit opener.
This mutant restores `urllib.request.urlopen` — the shipped behaviour that let
CPython's default redirect handler copy every header to a foreign host — and
requires the gate test to reject it.

Without this, "13/13 PASS" would only say the test can pass, which is what three
of my own probes in this cycle wrongly reported while no credential was attached
at all.
"""
import pathlib
import tempfile
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRATCH = pathlib.Path(tempfile.gettempdir()) / "specpack_redirect_mutant"
if SCRATCH.exists():
    shutil.rmtree(SCRATCH)
SCRATCH.mkdir(parents=True)
shutil.copytree(ROOT / "specpack", SCRATCH / "specpack",
                ignore=shutil.ignore_patterns("__pycache__"))
shutil.copytree(ROOT / "tests", SCRATCH / "tests",
                ignore=shutil.ignore_patterns("__pycache__", "js_client", "ts_client",
                                              "node_modules", "corpus"))

src = SCRATCH / "specpack" / "mcp_server.py"
s = src.read_text()

old = """        opener = urllib.request.build_opener(_NoCrossOriginCredential())
        try:
            with opener.open(req, timeout=CALL_TIMEOUT) as r:"""
new = """        try:
            with urllib.request.urlopen(req, timeout=CALL_TIMEOUT) as r:"""

if old not in s:
    print("NEGATIVE CONTROL BROKEN: the line it mutates is gone (fix moved)")
    sys.exit(1)

src.write_text(s.replace(old, new))
print("mutant written (pre-cycle-34: default redirect handler follows any host)")

r = subprocess.run([sys.executable, "tests/test_redirect_containment.py"],
                   cwd=SCRATCH, capture_output=True, text=True)
out = r.stdout.strip().splitlines()
print("\n".join(out[-4:]))
print("exit code:", r.returncode)

caught = [ln.strip() for ln in out if ln.strip().startswith("FAIL")]
print(f"\ncaught {len(caught)} failing checks:")
for c in caught:
    print("   " + c)

if r.returncode == 0 or not caught:
    print("\nNEGATIVE CONTROL FAILED: the test passes on the leaking redirect behaviour")
    sys.exit(1)
print("\nnegative control passed: the test rejects cross-origin credential forwarding")

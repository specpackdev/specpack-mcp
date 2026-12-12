#!/usr/bin/env python3
"""Negative control: the query-encoding test must FAIL on the pre-cycle-38 code.

One mutation, restoring shipped behaviour exactly: put the single `urlencode`
call back in place of `_encode_query`. That is the line the fix replaced, so the
mutant is the old product, not an invented bug.

Run with cwd=MUT so `python tests/...` resolves the mutant tree rather than the
pristine one — the cycle-36 trap, where a control passed because it imported the
source tree and not the mutant.

The control also prints where the mutant is, because "the test failed" is worth
nothing without the tree it failed on being the one it claims to measure.
"""
import pathlib
import tempfile
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
MUT = pathlib.Path(tempfile.gettempdir()) / "specpack_queryenc_mutant"
if MUT.exists():
    shutil.rmtree(MUT)
MUT.mkdir(parents=True)
shutil.copytree(ROOT / "specpack", MUT / "specpack",
                ignore=shutil.ignore_patterns("__pycache__"))
shutil.copytree(ROOT / "tests", MUT / "tests",
                ignore=shutil.ignore_patterns("__pycache__", "js_client", "ts_client",
                                              "node_modules", "corpus"))

spath = MUT / "specpack" / "mcp_server.py"
s = spath.read_text()
# Cycle 40 added a second argument (the declared styles) to this call, so match
# the call by its shape rather than its exact text: a control that breaks when a
# later cycle touches the same line reports a broken control, not a caught bug.
import re as _re

pat = _re.compile(r"(?m)^(?P<ind>[ ]+)qs, note = _encode_query\((?P<arg>.*)\)\n")
m = pat.search(s)
if not m:
    print("NEGATIVE CONTROL BROKEN: no `_encode_query(q...)` call to replace")
    sys.exit(1)
ind = m.group("ind")
old = m.group(0)
new = (f"{ind}u += (\"&\" if \"?\" in u else \"?\") + urllib.parse.urlencode(\n"
       f"{ind}    {{k: v for k, v in q.items() if v is not None}}, doseq=True\n"
       f"{ind})\n")
spath.write_text(s.replace(old, new, 1))
print(f"mutant written at {MUT} (pre-cycle-38: one urlencode for every value)")

r = subprocess.run([sys.executable, "tests/test_query_encoding.py"],
                   cwd=MUT, capture_output=True, text=True)
out = r.stdout.strip().splitlines()
print("\n".join(out[-6:]))
print("exit code:", r.returncode)

caught = [ln.strip() for ln in out if ln.strip().startswith("FAIL")]
print(f"\ncaught {len(caught)} failing checks:")
for c in caught:
    print("   " + c)

if r.returncode == 0 or not caught:
    print("\nNEGATIVE CONTROL FAILED: the test passes on the old query encoding")
    sys.exit(1)
print("\nnegative control passed: the test rejects dicts flattened into key names")

#!/usr/bin/env python3
"""Negative control: the pagination test must FAIL on the pre-cycle-18 code.

A test that has never failed is not evidence. This copies the package to a
scratch dir and replaces perform_call's retry loop with the cycle-17 behaviour
(no retry: one request, report truncated), then requires
tests/test_pagination.py to reject the mutant.
"""
import pathlib
import tempfile
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRATCH = pathlib.Path(tempfile.gettempdir()) / "specpack_paging_mutant"
if SCRATCH.exists():
    shutil.rmtree(SCRATCH)
SCRATCH.mkdir(parents=True)
shutil.copytree(ROOT / "specpack", SCRATCH / "specpack",
                ignore=shutil.ignore_patterns("__pycache__"))
shutil.copytree(ROOT / "tests", SCRATCH / "tests",
                ignore=shutil.ignore_patterns("__pycache__", "js_client", "ts_client",
                                              "node_modules"))

src = SCRATCH / "specpack" / "mcp_server.py"
s = src.read_text()

start = s.index("    # ------------------------------------------------ bounded auto-pagination")
end = s.index("# ------------------------------------------------------------------ rpc")

# Cycle 17 behaviour: one request, no retry, truncated reported with no body.
# NOTE: `_send` returns a result dict (cycle 35 added the retry layer), so the
# mutant must not unpack a tuple — an unpacking mutant raises before it can test
# anything and the control silently reports "0 caught".
MUTANT = '''    q = dict(query or {})
    tried = []
    res = _send(q)
    if "over" not in res:
        return res
    out = dict(res["out"])
    if res["over"]:
        out["truncated"] = True
        out["response_bytes"] = int(res["total"])
        out["body_preview"] = res["raw"][:2000]
        out["hint"] = "response exceeded the read cap; request a page and call again"
        return out
    if res["parsed"] is None:
        out["body_preview"] = res["raw"][:4000]
        out["note"] = "not JSON"
        return out
    out["body"] = res["parsed"]
    return out


'''
src.write_text(s[:start] + MUTANT + s[end:])
print("mutant written (cycle-17 behaviour: no retry, truncation only reported)")

r = subprocess.run([sys.executable, "tests/test_pagination.py"],
                   cwd=SCRATCH, capture_output=True, text=True)
print("\n".join(r.stdout.strip().splitlines()[-3:]))
print("exit code:", r.returncode)

caught = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().startswith("FAIL")]
print(f"\ncaught {len(caught)} failing checks:")
for c in caught:
    print("   " + c)

if r.returncode == 0 or not caught:
    print("\nNEGATIVE CONTROL FAILED: the test passes on a server with no retry")
    sys.exit(1)
print("\nnegative control passed: the test rejects a server with no pagination")

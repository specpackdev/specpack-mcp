#!/usr/bin/env python3
"""Negative control: the body-encoding test must FAIL on the pre-cycle-37 code.

Two mutations, both restoring shipped behaviour:
  1. compile: take `content`'s first media type unconditionally (no JSON
     preference) and ignore the Swagger 2.0 `in: body` form entirely.
  2. perform_call: `json.dumps(body)` for every body, as it always did.

Without this, "31/31 PASS" would only say the test can pass — the failure mode
this project has hit thirteen times, where the verifier, not the product, lied.

The mutant is run with cwd=MUT so `python -m`/sys.path resolve the mutant tree
rather than the pristine one (the cycle-36 trap), and the test prints the tree it
is serving before it measures anything.
"""
import pathlib
import tempfile
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
MUT = pathlib.Path(tempfile.gettempdir()) / "specpack_bodyenc_mutant"
if MUT.exists():
    shutil.rmtree(MUT)
MUT.mkdir(parents=True)
shutil.copytree(ROOT / "specpack", MUT / "specpack",
                ignore=shutil.ignore_patterns("__pycache__"))
shutil.copytree(ROOT / "tests", MUT / "tests",
                ignore=shutil.ignore_patterns("__pycache__", "js_client", "ts_client",
                                              "node_modules", "corpus"))

# ---------------------------------------------------------------- mutation 1
cpath = MUT / "specpack" / "compile.py"
c = cpath.read_text()

old_pick = """    chosen = None
    for ct in content:
        if _is_json_media(ct):
            chosen = ct
            break
    if chosen is None:
        chosen = next(iter(content))"""
new_pick = """    chosen = next(iter(content))  # mutant: first entry, whatever it is"""
if old_pick not in c:
    print("NEGATIVE CONTROL BROKEN: the media-preference block is gone (fix moved)")
    sys.exit(1)
c = c.replace(old_pick, new_pick)

old_sw2 = """    if body is None:
        for p in list(shared_params) + list(op.get("parameters") or []):"""
new_sw2 = """    if False:  # mutant: Swagger 2.0 `in: body` ignored, as before cycle 37
        for p in list(shared_params) + list(op.get("parameters") or []):"""
if old_sw2 not in c:
    print("NEGATIVE CONTROL BROKEN: the Swagger 2.0 block is gone (fix moved)")
    sys.exit(1)
c = c.replace(old_sw2, new_sw2)
cpath.write_text(c)

# ---------------------------------------------------------------- mutation 2
spath = MUT / "specpack" / "mcp_server.py"
s = spath.read_text()
old_enc = """        data, ctype, warn = _encode_body(body, (rec.get("body") or {}).get("content_type"))
        headers["Content-Type"] = ctype"""
new_enc = """        data = json.dumps(body).encode()  # mutant: every body as JSON
        headers["Content-Type"] = (rec.get("body") or {}).get("content_type") or "application/json\""""
if old_enc not in s:
    print("NEGATIVE CONTROL BROKEN: the encoder call is gone (fix moved)")
    sys.exit(1)
s = s.replace(old_enc, new_enc)
spath.write_text(s)
print("mutant written (pre-cycle-37: first media type wins, every body sent as JSON)")

r = subprocess.run([sys.executable, "tests/test_body_encoding.py"],
                   cwd=MUT, capture_output=True, text=True)
out = r.stdout.strip().splitlines()
print("\n".join(out[-5:]))
print("exit code:", r.returncode)

caught = [ln.strip() for ln in out if ln.strip().startswith("FAIL")]
print(f"\ncaught {len(caught)} failing checks:")
for c_ in caught[:20]:
    print("   " + c_)

if r.returncode == 0 or not caught:
    print("\nNEGATIVE CONTROL FAILED: the test passes on the old encoding behaviour")
    sys.exit(1)
print("\nnegative control passed: the test rejects JSON-for-everything")

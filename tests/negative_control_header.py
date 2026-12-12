#!/usr/bin/env python3
"""Negative control: test_header_params.py must FAIL on shipped 0.1.4 behaviour.

Two mutations, both restoring shipped behaviour exactly:
  1. `perform_call` no longer accepts caller headers (the 0.1.4 signature).
  2. the dispatcher drops the `headers` argument (the 0.1.4 call line).

Either one alone would leave a hole, so the control reverts both — that IS the
old product, not an invented bug. Runnable tree is a copy in scratch; the test
runs with cwd inside the mutant so `python tests/...` imports the mutant, not
the pristine tree (the cycle-36 trap: a control that passed because it imported
the source tree and not the mutant).
"""
import pathlib
import tempfile
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
MUT = pathlib.Path(tempfile.gettempdir()) / "specpack_header_mutant"
if MUT.exists():
    shutil.rmtree(MUT)
MUT.mkdir(parents=True)
shutil.copytree(ROOT / "specpack", MUT / "specpack",
                ignore=shutil.ignore_patterns("__pycache__"))
shutil.copytree(ROOT / "tests", MUT / "tests",
                ignore=shutil.ignore_patterns("__pycache__", "js_client",
                                              "node_modules", "corpus"))

spath = MUT / "specpack" / "mcp_server.py"
s = spath.read_text()

# 1. drop the parameter, and make the body ignore it
old_sig = """def perform_call(index: Index, op_id, path_params=None, query=None, body=None,
                 caller_headers=None):"""
new_sig = """def perform_call(index: Index, op_id, path_params=None, query=None, body=None,
                 caller_headers=None):
    caller_headers = None  # MUTANT: 0.1.4 could not send a header parameter"""
assert old_sig in s, "signature not found"
s = s.replace(old_sig, new_sig)

# 2. the dispatcher forgets the argument — the silent drop
old_disp = """                res = perform_call(index, a.get("id", ""), a.get("path_params"),
                                   a.get("query"), a.get("body"), a.get("headers"))"""
new_disp = """                res = perform_call(index, a.get("id", ""), a.get("path_params"),
                                   a.get("query"), a.get("body"))"""
assert old_disp in s, "dispatch line not found"
s = s.replace(old_disp, new_disp)

# 3. the tool contract no longer advertises the slot
old_tool = """                "headers": {"type": "object"},
"""
assert old_tool in s, "tool schema line not found"
s = s.replace(old_tool, "")

spath.write_text(s)

print(f"mutant tree : {MUT}")
print("reverted    : perform_call header slot, dispatcher forwarding, tool schema")
print("run the gate test against it:\n")

p = subprocess.run([sys.executable, "tests/test_header_params.py"],
                   cwd=str(MUT), capture_output=True, text=True)
print(p.stdout.strip()[-3000:])
if p.stderr.strip():
    print("stderr:", p.stderr.strip()[-500:])

fails = p.stdout.count("  FAIL  ")
print(f"\nCONTROL RESULT: {fails} checks failed, exit={p.returncode}")
if p.returncode == 0 or fails == 0:
    print("CONTROL INVALID — the test passes on the pre-fix product, so it guards nothing")
    sys.exit(1)
print("CONTROL VALID — the test detects the shipped defect")

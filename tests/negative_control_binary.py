#!/usr/bin/env python3
"""Negative control: the binary-payload test must FAIL on the pre-cycle-48 code.

Two independent halves of the fix, reverted one at a time, because each protects
a different direction and a single revert could hide a half that does nothing:

  1. REQUEST side — restore "multipart and octet-stream are sent as JSON with a
     warning", i.e. exactly what shipped in 0.1.12.
  2. RESPONSE side — restore "decode the bytes as UTF-8 and call them a
     malformed response", i.e. the mojibake path.

Each mutant is a COPY of the tree, run with cwd=MUT so `python -m`/sys.path
resolve the mutant rather than the pristine tree (the cycle-36 trap, which
produced a control that protected nothing). The test prints the tree it is
serving before it measures anything.
"""
import pathlib
import tempfile
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE = pathlib.Path(tempfile.gettempdir()) / "specpack_binary48"
def make_mutant(tag):
    mut = BASE / tag
    if mut.exists():
        shutil.rmtree(mut)
    mut.mkdir(parents=True)
    shutil.copytree(ROOT / "specpack", mut / "specpack",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "tests", mut / "tests",
                    ignore=shutil.ignore_patterns("__pycache__", "js_client",
                                                  "ts_client", "node_modules",
                                                  "corpus"))
    return mut


def run(mut):
    r = subprocess.run([sys.executable, "tests/test_binary_payloads.py"],
                       cwd=mut, capture_output=True, text=True)
    out = r.stdout.strip().splitlines()
    caught = [ln.strip() for ln in out if ln.strip().startswith("FAIL")]
    return r.returncode, caught, out


MUT_REQ = """    if bare == "multipart/form-data":
        raw, ctype, note = _multipart_body(body)
        return raw, ctype, note

    if bare == "application/octet-stream":"""

MUT_REQ_NEW = """    if False:  # mutant: pre-0.1.13 — binary request bodies are not encoded
        return _multipart_body(body)[:2] + ("",)
    if False:"""

MUT_RESP = """        binary_ct = _is_binary_response(res.get("content_type"), body_bytes[:HEAD_PROBE])
        if binary_ct:"""

MUT_RESP_NEW = """        binary_ct = ""  # mutant: pre-0.1.13 — bytes are never treated as binary
        if binary_ct:"""

MUT_DESC = """    if binary:
        out["binary"] = binary"""

MUT_DESC_NEW = """    if False:  # mutant: describe never says an operation carries bytes
        out["binary"] = binary"""

MUT_SNIFF = """    head = head or b""
    return b"\\x00" in head or b"\\xff\\xfe" in head[:2]"""

MUT_SNIFF_NEW = """    return False  # mutant: no sniffing when the server mislabels"""

failures = []

# ---------------------------------------------------------------- 1: requests
mut = make_mutant("requests")
p = mut / "specpack" / "mcp_server.py"
s = p.read_text()
if MUT_REQ not in s:
    print("NEGATIVE CONTROL BROKEN: the request-side block is gone (fix moved)")
    sys.exit(1)
p.write_text(s.replace(MUT_REQ, MUT_REQ_NEW))
print("mutant 'requests' written (multipart/octet-stream sent as JSON again)")
code, caught, out = run(mut)
print("\n".join(out[-6:]))
print(f"  exit {code}, caught {len(caught)} failing checks")
for c in caught[:8]:
    print("   " + c)
if code == 0 or not caught:
    failures.append("request side: the test passes with binary bodies unsupported")

# ---------------------------------------------------------------- 2: responses
mut = make_mutant("responses")
p = mut / "specpack" / "mcp_server.py"
s = p.read_text()
if MUT_RESP not in s:
    print("NEGATIVE CONTROL BROKEN: the response-side block is gone (fix moved)")
    sys.exit(1)
p.write_text(s.replace(MUT_RESP, MUT_RESP_NEW))
print("\nmutant 'responses' written (bytes never reported as binary)")
code, caught, out = run(mut)
print("\n".join(out[-6:]))
print(f"  exit {code}, caught {len(caught)} failing checks")
for c in caught[:8]:
    print("   " + c)
if code == 0 or not caught:
    failures.append("response side: the test passes with mojibake responses")

# ---------------------------------------------------------------- 3: the sniff
mut = make_mutant("sniff")
p = mut / "specpack" / "mcp_server.py"
s = p.read_text()
if MUT_SNIFF not in s:
    print("NEGATIVE CONTROL BROKEN: the sniff block is gone (fix moved)")
    sys.exit(1)
p.write_text(s.replace(MUT_SNIFF, MUT_SNIFF_NEW))
print("\nmutant 'sniff' written (a mislabelled binary answer is unanswered)")
code, caught, out = run(mut)
print("\n".join(out[-6:]))
print(f"  exit {code}, caught {len(caught)} failing checks")
for c in caught[:8]:
    print("   " + c)
if code == 0 or not caught:
    failures.append("sniffing: the test passes when a binary body is labelled octet-stream")

# ---------------------------------------------------------------- 4: describe
mut = make_mutant("describe")
p = mut / "specpack" / "mcp_server.py"
s = p.read_text()
if MUT_DESC not in s:
    print("NEGATIVE CONTROL BROKEN: the describe block is gone (fix moved)")
    sys.exit(1)
p.write_text(s.replace(MUT_DESC, MUT_DESC_NEW))
print("\nmutant 'describe' written (describe never marks a binary operation)")
code, caught, out = run(mut)
print("\n".join(out[-6:]))
print(f"  exit {code}, caught {len(caught)} failing checks")
for c in caught[:8]:
    print("   " + c)
if code == 0 or not caught:
    failures.append("describe: the test passes when describe hides the binary flag")

shutil.rmtree(BASE, ignore_errors=True)
if failures:
    print("NEGATIVE CONTROL FAILED:")
    for f in failures:
        print("   " + f)
    sys.exit(1)
print("negative control passed: each half of the fix is caught when reverted "
      "on its own")

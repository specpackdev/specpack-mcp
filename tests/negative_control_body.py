#!/usr/bin/env python3
"""Negative control: the body-integrity test must FAIL on the pre-fix code.

A test that has never failed is not evidence. This copies the package to a
scratch dir, reverts perform_call's response handling to the old silent-truncation
behaviour, and requires the new test to reject the mutant.

The mutant is built by replacing everything from `def perform_call(` up to the
rpc section — anchored on a *function name*, not on a line I might refactor.
Cycle 18 refactored the request path into a closure and this script died with
`ValueError: substring not found`; a control that cannot build a mutant has
silently stopped protecting anything.
"""
import pathlib
import tempfile
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRATCH = pathlib.Path(tempfile.gettempdir()) / "specpack_body_mutant"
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

start = s.index("def perform_call(")
end = s.index("# ------------------------------------------------------------------ rpc")

# The pre-cycle-17 behaviour, in full: one request, silent cut, fragment as body.
MUTANT = '''def perform_call(index: Index, op_id, path_params=None, query=None, body=None):
    if os.environ.get("SPECPACK_ALLOW_CALLS") != "1":
        return {"error": "live calls disabled"}
    rec = index.by_id.get(op_id)
    if not rec:
        return {"error": f"unknown operation id {op_id!r}"}
    url = rec.get("url") or rec["p"]
    for k, v in (path_params or {}).items():
        url = url.replace("{" + k + "}", urllib.parse.quote(str(v), safe=""))
    if query:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(
            {k: v for k, v in query.items() if v is not None}, doseq=True)
    headers = {"Accept": "application/json", "User-Agent": f"specpack/{VERSION}"}
    data = None
    if body is not None and rec["m"] not in ("GET", "HEAD"):
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=rec["m"])
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read(MAX_BODY).decode("utf-8", "replace")
            status = r.status
    except urllib.error.HTTPError as e:
        raw = e.read(MAX_BODY).decode("utf-8", "replace")
        status = e.code
    except Exception as e:
        return {"error": f"request failed: {e!r}", "url": url}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = raw[:4000]
    return {"status": status, "url": url, "body": parsed}


'''
src.write_text(s[:start] + MUTANT + s[end:])
print("mutant written (old silent-truncation behaviour restored)")

r = subprocess.run([sys.executable, "tests/test_body_integrity.py"],
                   cwd=SCRATCH, capture_output=True, text=True)
tail = r.stdout.strip().splitlines()[-4:]
print("\n".join(tail))
print("exit code:", r.returncode)

caught = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().startswith("FAIL")]
print(f"\ncaught {len(caught)} failing checks:")
for c in caught:
    print("   " + c)

if r.returncode == 0 or not caught:
    print("\nNEGATIVE CONTROL FAILED: the integrity test passes on a server that")
    print("hands back a cut body as if it were the response")
    sys.exit(1)
print("\nnegative control passed: the integrity test rejects silent truncation")

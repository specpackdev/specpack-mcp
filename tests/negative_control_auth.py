#!/usr/bin/env python3
"""Negative control: the auth test must FAIL on the pre-cycle-19 behaviour.

A test that has never failed is not evidence. This copies the package to a
scratch dir and restores the old credential placement — take the FIRST declared
scheme, and send "Authorization: Bearer <token>" for anything that is not
apiKey-in-header — then requires tests/test_auth.py to reject the mutant.

The mutant is the exact shape of the shipped defect, so a pass here means the
19 checks really are pinning the fix and not just describing it.
"""
import pathlib
import tempfile
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRATCH = pathlib.Path(tempfile.gettempdir()) / "specpack_auth_mutant"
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

start = s.index("def _apply_auth(headers, q, rec, manifest):")
end = s.index("def perform_call(index: Index, op_id")

MUTANT = '''def _apply_auth(headers, q, rec, manifest):
    """Cycle-18 behaviour: first declared scheme, token always as a header."""
    token = os.environ.get("SPECPACK_TOKEN")
    scheme = next(iter((manifest.get("security_schemes") or {}).values()), None) or {}
    if token:
        if scheme.get("type") == "apiKey" and scheme.get("in") == "header":
            headers[scheme.get("param") or "X-API-Key"] = token
        else:
            headers["Authorization"] = f"Bearer {token}"
    return None


'''
src.write_text(s[:start] + MUTANT + s[end:])
print("mutant written (cycle-18 behaviour: first scheme only, bearer for everything)")

r = subprocess.run([sys.executable, "tests/test_auth.py"],
                   cwd=SCRATCH, capture_output=True, text=True)
print("\n".join(r.stdout.strip().splitlines()[-3:]))
print("exit code:", r.returncode)

caught = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().startswith("FAIL")]
print(f"\ncaught {len(caught)} failing checks:")
for c in caught:
    print("   " + c)

if r.returncode == 0 or not caught:
    print("\nNEGATIVE CONTROL FAILED: the test passes on the old credential placement")
    sys.exit(1)
print("\nnegative control passed: the test rejects the first-scheme-only placement")

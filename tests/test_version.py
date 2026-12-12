#!/usr/bin/env python3
"""The version the client is told must be the version that shipped.

`initialize` returns `serverInfo.version`, and it read 0.1.0 while the project
had shipped 0.1.2 — three releases of drift that no test compared, because every
test either ignored the field or compared it to itself. A number a user checks
first should not be the one number nobody verifies.

Checks:
  1. mcp_server.VERSION == pyproject.toml [project] version
  2. the installed distribution version (when importable) agrees too
  3. the value reaches the wire in `initialize`, not just the constant
"""
import json
import os
import re
import subprocess
import sys

ROOT = os.environ.get("SPECPACK_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
checks, fails = [], []


def check(name, ok, detail=""):
    checks.append(name)
    if not ok:
        fails.append(f"{name}: {detail}")
    print(f"    [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail and not ok else ""))


from specpack import mcp_server  # noqa: E402

toml = open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8").read()
m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', toml)
declared = m.group(1) if m else None
check("pyproject declares a version", bool(declared), str(declared))
check("mcp_server.VERSION matches pyproject", mcp_server.VERSION == declared,
      f"{mcp_server.VERSION!r} != {declared!r}")

try:
    from importlib.metadata import version as dist_version
    installed = dist_version("specpack-mcp")
    check("the installed distribution agrees", installed == mcp_server.VERSION,
          f"dist {installed!r} != module {mcp_server.VERSION!r}")
except Exception as exc:  # noqa: BLE001 — not installed is not a product defect
    check("installed-distribution check skipped (package not installed here)", True, repr(exc))

# 3. the value actually reaches the client
import tempfile  # noqa: E402

tmp = tempfile.mkdtemp(prefix="ver36_")
json.dump({"title": "v", "version": "1", "operation_count": 1,
           "base_url": "http://127.0.0.1:1", "security_schemes": {}},
          open(os.path.join(tmp, "manifest.json"), "w"))
open(os.path.join(tmp, "operations.jsonl"), "w").write(
    json.dumps({"id": "a/get", "m": "GET", "p": "/a", "url": "http://127.0.0.1:1/a",
                "s": "a", "params": [], "tags": []}) + "\n")
req = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
proc = subprocess.run([sys.executable, "-c",
                       "import sys; from specpack.mcp_server import main; main()", tmp],
                      input=json.dumps(req) + "\n", capture_output=True, text=True,
                      timeout=60, env=dict(os.environ, PYTHONPATH=ROOT))
wire = None
for line in proc.stdout.splitlines():
    line = line.strip()
    if line.startswith("{"):
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("id") == 1:
            wire = (msg.get("result") or {}).get("serverInfo", {}).get("version")
check("initialize reports the same version over the wire", wire == mcp_server.VERSION,
      f"wire {wire!r} != module {mcp_server.VERSION!r}")

print()
if fails:
    print(f"FAILED {len(fails)}/{len(checks)}: {fails}")
    sys.exit(1)
print(f"ALL {len(checks)} VERSION CHECKS PASSED (v{mcp_server.VERSION})")

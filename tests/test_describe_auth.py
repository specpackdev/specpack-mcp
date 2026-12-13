#!/usr/bin/env python3
"""`describe` must say which credential THIS operation needs.

Before this test, describe showed only the manifest-wide `security_schemes` —
the set of schemes the API knows — and never which one the operation takes.
Measured over the 45-spec apis.guru corpus (656 operations): 244 of them (37%)
require something other than the document default (vercel 111/113 ops, adyen,
twilio, datastore). An agent could not tell "basic OR bearer" from "bearer
only" at describe time, so it chose from the global list.

The field is emitted ONLY when it differs from the root default. That keeps
inheriting operations free and leaves GitHub (no security) and Stripe (uniform
root default) byte-identical to the published indexes, so no published figure
moves. Measured cost over the corpus: +1.6% of describe tokens, paid by the
37% of operations that actually override.
"""
import json
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from specpack.compile import compile_spec  # noqa: E402
from specpack.mcp_server import Index  # noqa: E402

fails = []
count = 0


def check(ok, label, detail=""):
    global count
    count += 1
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(label)


SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "describe auth", "version": "1"},
    "servers": [{"url": "https://example.test"}],
    "components": {"securitySchemes": {
        "basicAuth": {"type": "http", "scheme": "basic"},
        "bearerAuth": {"type": "http", "scheme": "bearer"},
        "keyHeader": {"type": "apiKey", "in": "header", "name": "X-Api-Key"},
    }},
    # Root default: bearer only.
    "security": [{"bearerAuth": []}],
    "paths": {
        "/inherit": {"get": {"operationId": "inherit", "summary": "root default",
                             "responses": {"200": {"description": "ok"}}}},
        "/only-key": {"get": {"operationId": "only_key", "summary": "key only",
                              "security": [{"keyHeader": []}],
                              "responses": {"200": {"description": "ok"}}}},
        "/either": {"get": {"operationId": "either", "summary": "key or bearer",
                            "security": [{"keyHeader": []}, {"bearerAuth": []}],
                            "responses": {"200": {"description": "ok"}}}},
        "/open": {"get": {"operationId": "open", "summary": "no auth",
                          "security": [],
                          "responses": {"200": {"description": "ok"}}}},
        "/same-as-root": {"get": {"operationId": "same", "summary": "restates root",
                                  "security": [{"bearerAuth": []}],
                                  "responses": {"200": {"description": "ok"}}}},
    },
}


def idx_from(spec):
    d = tempfile.mkdtemp()
    f = pathlib.Path(d) / "s.json"
    f.write_text(json.dumps(spec))
    out = tempfile.mkdtemp()
    compile_spec(str(f), out)
    return Index(out), out


idx, IDXDIR = idx_from(SPEC)

# 1. An inheriting operation pays nothing: the root default is the manifest's job.
d = idx.describe("inherit")
check("auth" not in d, "inheriting op carries no auth field", json.dumps(d.get("auth")))
check("security_schemes" in d, "scheme list still present on describe")

# 2. An operation that names a different scheme says so, in spec order.
d = idx.describe("only_key")
check(d.get("auth") == [["keyHeader"]], "override names its own scheme",
      json.dumps(d.get("auth")))

# 3. Alternatives keep spec order (they are tried in that order by perform_call).
d = idx.describe("either")
check(d.get("auth") == [["keyHeader"], ["bearerAuth"]],
      "alternatives keep spec order", json.dumps(d.get("auth")))

# 4. `security: []` is "no auth", NOT "inherit" — the distinction cycle 19 made
#    in perform_call must be visible in the contract too.
d = idx.describe("open")
check(d.get("auth") == "none", "explicit no-auth is reported as 'none'",
      json.dumps(d.get("auth")))

# 5. Redundant override (operation restating the root) is free — absence says it.
d = idx.describe("same")
check("auth" not in d, "override equal to root is not paid twice",
      json.dumps(d.get("auth")))

# 6. A spec with no security anywhere: schemes may still be declared, but the
#    per-operation requirement is inheritance and must say nothing.
nos = json.loads(json.dumps(SPEC))
del nos["security"]
for p in nos["paths"].values():
    for op in p.values():
        op.pop("security", None)
idx2, _ = idx_from(nos)
for op_id in ("inherit", "either"):
    d = idx2.describe(op_id)
    check("auth" not in d, f"no root security: describe({op_id}) says nothing",
          json.dumps(d.get("auth")))
# ...and an explicit `security: []` still reports "none" even without a root.
nos["paths"]["/open"]["get"]["security"] = []
idx3, _ = idx_from(nos)
d = idx3.describe("open")
check(d.get("auth") == "none", "explicit no-auth reported with no root default",
      json.dumps(d.get("auth")))

# 7. The payload stays compact: no null padding, no internal keys.
d = idx.describe("only_key")
check(not ({"i", "p"} & set(d)), "no internal keys leak into describe")
check(all(isinstance(a, list) for a in d.get("auth") or []),
      "auth is a list of alternatives")

# 8. Reported through a real MCP JSON-RPC frame, not just the Python call.
import subprocess
proc = subprocess.Popen(
    [sys.executable, "-c",
     "import sys;from specpack.mcp_server import main;main()", IDXDIR],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                   "clientInfo": {"name": "t", "version": "1"}}}
call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "specpack_describe", "arguments": {"id": "only_key"}}}
out, err = proc.communicate(json.dumps(init) + "\n" + json.dumps(call) + "\n", timeout=60)
res = [json.loads(l) for l in out.splitlines() if l.strip() and json.loads(l).get("id") == 2]
payload = None
if res:
    payload = json.loads(res[0]["result"]["content"][0]["text"])
check(payload is not None and payload.get("auth") == [["keyHeader"]],
      "auth survives the JSON-RPC layer", json.dumps(payload.get("auth") if payload else None))

print()
if fails:
    print(f"FAILED {len(fails)}/{count}: {fails}")
    sys.exit(1)
print(f"ALL {count} DESCRIBE-AUTH CHECKS PASSED")

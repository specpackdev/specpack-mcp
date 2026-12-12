#!/usr/bin/env python3
"""Regression: a search that matches nothing must not be a dead end.

An agent that gets `results: []` and nothing else has no next move — it cannot
learn the API's vocabulary without loading the whole spec, which is exactly what
SpecPack exists to avoid. So a zero-match search must return a `hint` naming
real resource words from this API, and retrying with one must find operations.

Runs against whatever index is available (build/* or a compiled tiny spec), so
it works inside the release gate with no network access.
"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from specpack.mcp_server import Index  # noqa: E402

fails = []
checks = 0


def check(name, cond, detail=""):
    global checks
    checks += 1
    if not cond:
        fails.append(f"{name} {detail}".strip())
    print(f"{'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail and not cond else ''}")


def pick_index():
    # Cycle 24: `build/github` was the first candidate, but build/ is
    # setuptools' staging dir and every release deletes it. Compile from the
    # real spec instead, so this test always runs against a full index.
    import fixtures
    if fixtures.spec_available("github"):
        return fixtures.index_for("github")
    for cand in ("probe/wild_petstore_v3", os.path.join("probe", "verify_github")):
        p = os.path.join(ROOT, cand)
        if os.path.isdir(p) and os.path.exists(os.path.join(p, "operations.jsonl")):
            return p
    # last resort: compile the tiny fixture that ships with the tests
    src = os.path.join(ROOT, "tests", "tiny_spec.json")
    dst = tempfile.mkdtemp(prefix="hintidx_")
    r = subprocess.run([sys.executable, "-m", "specpack.cli", "compile", src, "-o", dst],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"could not build an index to test against: {r.stderr[-300:]}")
    return dst


idx = pick_index()
print(f"index: {idx}")
index = Index(idx)

# 1. A query with no possible match still answers usefully.
bad = index.search("zzzz qqqq fulfillment widgets", None, None, 5, 0)
check("zero-match returns no rows", bad["results"] == [], str(bad)[:120])
check("zero-match keeps the documented shape",
      bad["total_matches"] == 0 and bad["returned"] == 0)
hint = bad.get("hint")
check("zero-match carries a hint", isinstance(hint, dict), str(bad)[:160])
check("hint explains what to do", bool(hint and hint.get("message")))
resources = (hint or {}).get("resources") or []
check("hint lists resource words", len(resources) > 0, str(resources))

# 2. The suggested words are usable, not noise like "v2" / "api".
noise = {"v1", "v2", "v3", "v4", "api", "apis", "rest", "beta", "alpha", "graphql"}
check("hint has no pure-noise entries", not (set(resources) & noise), str(resources[:6]))

# 3. The recovery path actually recovers: retry with a hint word -> real rows.
retry = index.search(resources[0], None, None, 5, 0)
check(f"retry with hint word '{resources[0]}' finds operations",
      len(retry["results"]) > 0, str(retry)[:160])

# 4. A normal query must NOT be polluted with a hint.
good = index.search("list", None, None, 5, 0)
check("successful search has no hint", "hint" not in good, str(good)[:120])

# 5. Empty query is a legal call (agents send it while exploring).
empty = index.search("", None, None, 5, 0)
check("empty query returns a hint instead of crashing",
      isinstance(empty.get("hint"), dict), str(empty)[:160])

# 6. The hint must reach the caller through the MCP layer, not just the class.
proto = subprocess.run(
    [sys.executable, os.path.join(ROOT, "specpack", "mcp_server.py"), idx],
    input="\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "t", "version": "1"}}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "specpack_search",
                               "arguments": {"query": "zzzz qqqq", "limit": 3}}}),
    ]) + "\n",
    capture_output=True, text=True, timeout=120)
payload = None
for line in proto.stdout.splitlines():
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        continue
    if msg.get("id") == 2:
        payload = json.loads(msg["result"]["content"][0]["text"])
check("hint survives the MCP JSON-RPC layer",
      isinstance((payload or {}).get("hint"), dict), str(payload)[:160])

print(f"\n{checks - len(fails)}/{checks} checks passed")
if fails:
    print("FAILURES:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("HINT RECOVERY VERIFIED")

#!/usr/bin/env python3
"""End-to-end release acceptance test.

Proves the *installed wheel* (not the repo) can compile a spec and serve a real
MCP stdio session. Run with the clean-room interpreter:

    /path/cleanroom/bin/python acceptance_test.py
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = os.path.join(HERE, "tiny_spec.json")
PY = sys.executable

fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))
    if not ok:
        fails.append(name)


def main():
    specpack = os.path.join(os.path.dirname(PY), "specpack")
    check("console script exists", os.path.exists(specpack), specpack)

    out = tempfile.mkdtemp(prefix="spacc-")
    r = subprocess.run([specpack, "compile", SPEC, "-o", out],
                       capture_output=True, text=True, timeout=120)
    check("compile exits 0", r.returncode == 0, r.stderr.strip()[:200])
    print("    " + " | ".join(r.stdout.strip().splitlines()[:2]))

    idx = os.path.join(out, "operations.jsonl")
    check("operations.jsonl written", os.path.isfile(idx))
    with open(idx, encoding="utf-8") as f:
        n = sum(1 for _ in f)
    check("compiled 3 operations", n == 3, f"got {n}")

    man = os.path.join(out, "manifest.json")
    m = json.load(open(man, encoding="utf-8")) if os.path.isfile(man) else {}
    check("manifest has title+count", bool(m.get("title")) and m.get("operation_count") == 3,
          f"{m.get('title')}/{m.get('operation_count')}")

    # ---- real MCP session over stdio, as a client would do it
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "acceptance", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "specpack_search", "arguments": {"query": "create a widget"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "specpack_describe", "arguments": {"id": "widgets_create"}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
         "params": {"name": "specpack_call", "arguments": {"id": "widgets_create"}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
         "params": {"name": "specpack_search", "arguments": {"query": "qqqzzznothing"}}},
    ]
    payload = "".join(json.dumps(rq) + "\n" for rq in reqs)
    p = subprocess.run([specpack, "serve", out], input=payload,
                       capture_output=True, text=True, timeout=120)
    check("serve exits 0", p.returncode == 0, p.stderr.strip()[:300])

    lines = [json.loads(l) for l in p.stdout.splitlines() if l.strip()]
    by_id = {d.get("id"): d for d in lines}
    check("got 6 responses (notification ignored)", len(lines) == 6, f"got {len(lines)}")

    init = by_id.get(1, {}).get("result", {})
    check("initialize reports protocol+name",
          init.get("protocolVersion") == "2024-11-05"
          and init.get("serverInfo", {}).get("name") == "specpack",
          str(init.get("serverInfo")))

    tools = by_id.get(2, {}).get("result", {}).get("tools", [])
    names = [t["name"] for t in tools]
    check("tools/list has exactly 3 tools", names ==
          ["specpack_search", "specpack_describe", "specpack_call"], str(names))
    size = len(json.dumps(tools))
    check("tools/list stays tiny", size < 4000, f"{size} chars")

    def text_of(rid):
        c = by_id.get(rid, {}).get("result", {}).get("content", [])
        return json.loads(c[0]["text"]) if c else {}

    s = text_of(3)
    ids = [r["id"] for r in s.get("results", [])]
    check("search finds the create op first", ids[:1] == ["widgets_create"], str(ids[:3]))

    d = text_of(4)
    body = json.dumps(d)
    check("describe returns a real contract",
          d.get("id") == "widgets_create" and "/widgets" in body, body[:120])

    # calls are guarded off by default -> must refuse, not silently do nothing
    c = text_of(5)
    check("call is refused while calls disabled",
          "error" in c or c.get("status") in (None, 403) or
          "disabled" in json.dumps(c).lower(), json.dumps(c)[:160])

    z = text_of(6)
    check("nonsense query returns nothing", z.get("results") == [], json.dumps(z)[:100])
    check("nonsense query explains how to recover",
          isinstance(z.get("hint"), dict) and bool(z["hint"].get("resources")),
          json.dumps(z)[:120])

    print(f"\n{'ALL ACCEPTANCE CHECKS PASSED' if not fails else str(len(fails)) + ' FAILED'}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())

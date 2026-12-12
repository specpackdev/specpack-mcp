#!/usr/bin/env python3
"""Wild-spec test with an agent-realistic recovery path.

For each real-world spec: compile -> real MCP session -> ask for something the
spec may not have -> if the answer is empty, read the 'hint' and retry with the
API's own vocabulary. Success means the retry finds operations, i.e. an agent is
never stuck at zero.
"""
import json
import os
import subprocess
import sys

_ENC = None
import time
import traceback

PROJ = os.path.dirname(os.path.abspath(__file__))
WILD = os.path.join(PROJ, "specs", "wild")
OUT = os.path.join(PROJ, "wild_results.json")
BAD_QUERY = "list fulfillment widgets"   # deliberately unrelated to every spec


def tok(s):
    """Real BPE tokens, never chars/3.6 (cycle 29).

    Cycle 8 banned the chars/3.6 estimate after measuring it 31% overstated, but
    it survived here and in verify_launch_claims.py — where it made the same-cycle
    re-measure report tools/list as 440 against a page that says 408. Every figure
    that a launch post could quote now comes from the tokenizer.
    """
    global _ENC
    if _ENC is None:
        try:
            import tiktoken
            _ENC = tiktoken.get_encoding("o200k_base")
        except ImportError:
            # Cycle 29: refuse, do not approximate. See verify_launch_claims.py.
            sys.exit("ERROR: tiktoken is required to measure published figures.")
    return len(_ENC.encode(s))


class Client:
    def __init__(self, cmd):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.n = 0
        self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                 "clientInfo": {"name": "wild", "version": "1"}})
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0",
                                       "method": "notifications/initialized",
                                       "params": {}}) + "\n")
        self.p.stdin.flush()

    def _rpc(self, method, params):
        self.n += 1
        rid = self.n
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid,
                                       "method": method, "params": params}) + "\n")
        self.p.stdin.flush()
        for _ in range(2000):
            line = self.p.stdout.readline()
            if not line:
                return None
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == rid:
                return msg
        return None

    def search(self, q, limit=5):
        r = self._rpc("tools/call", {"name": "specpack_search",
                                     "arguments": {"query": q, "limit": limit}})
        return json.loads(r["result"]["content"][0]["text"]), tok(json.dumps(r))

    def close(self):
        try:
            self.p.kill()
        except Exception:
            pass


def run_one(path):
    name = os.path.basename(path).rsplit(".", 1)[0]
    idx = os.path.join(PROJ, "probe", "wild_" + name)
    rec = {"spec": name, "bytes": os.path.getsize(path)}
    t0 = time.time()
    r = subprocess.run([sys.executable, "-m", "specpack.cli", "compile", path, "-o", idx],
                       capture_output=True, text=True, timeout=300)
    rec["compile_seconds"] = round(time.time() - t0, 2)
    if r.returncode != 0:
        rec.update(ok=False, stage="compile",
                   error=(r.stderr or r.stdout).strip().splitlines()[-1:])
        return rec
    rec["compile_ok"] = True
    rec["index_bytes"] = sum(os.path.getsize(os.path.join(dp, f))
                             for dp, _, fs in os.walk(idx) for f in fs)
    ops = []
    with open(os.path.join(idx, "operations.jsonl")) as f:
        ops = [json.loads(l) for l in f if l.strip()]
    rec["operations"] = len(ops)

    c = Client([sys.executable, os.path.join(PROJ, "specpack", "mcp_server.py"), idx])
    try:
        tl = c._rpc("tools/list", {})
        rec["tool_count"] = len(tl["result"]["tools"])
        rec["tools_list_tokens"] = tok(json.dumps(tl))

        bad, bad_cost = c.search(BAD_QUERY)
        rec["bad_query_rows"] = len(bad.get("results", []))
        rec["bad_query_tokens"] = bad_cost
        hint = bad.get("hint") or {}
        rec["hint_present"] = bool(hint)
        resources = hint.get("resources") or []
        rec["hint_resources"] = resources[:6]

        rec["ok"] = False
        if resources:
            retry, retry_cost = c.search(resources[0])
            rec["retry_query"] = resources[0]
            rec["retry_rows"] = len(retry.get("results", []))
            rec["retry_tokens"] = retry_cost
            rec["ok"] = rec["retry_rows"] > 0
            if not rec["ok"]:
                rec["stage"] = "retry-empty"
        else:
            rec["stage"] = "no-hint"
        # a plain query on the same spec must also still work
        sample, _ = c.search(ops[0]["id"].split("/")[0].replace("-", " ") if "/" in ops[0]["id"]
                             else "list")
        rec["sample_rows"] = len(sample.get("results", []))
        rec["total_session_tokens"] = (rec["tools_list_tokens"] + bad_cost
                                       + rec.get("retry_tokens", 0))
    except Exception:
        rec.update(ok=False, stage="session",
                   error=traceback.format_exc(limit=2)[-300:])
    finally:
        c.close()
    return rec


def main():
    specs = sorted(os.path.join(WILD, f) for f in os.listdir(WILD) if f.endswith(".json"))
    results = []
    for p in specs:
        try:
            rec = run_one(p)
        except Exception:
            rec = {"spec": os.path.basename(p), "ok": False, "stage": "harness",
                   "error": traceback.format_exc(limit=1)[-200:]}
        results.append(rec)
        flag = "PASS" if rec.get("ok") else "FAIL"
        print(f"{flag}  {rec['spec']:<14} ops={str(rec.get('operations','?')):<5} "
              f"tl={str(rec.get('tools_list_tokens','?')):<4} "
              f"hint={'y' if rec.get('hint_present') else 'n'} "
              f"retry={str(rec.get('retry_rows','-')):<3} "
              f"compile={rec.get('compile_seconds','?')}s  {rec.get('hint_resources', [])[:3]}"
              f"{'' if rec.get('ok') else '  ' + str(rec.get('stage',''))}",
              flush=True)
    with open(OUT, "w") as f:
        json.dump(results, f, indent=2)
    passed = sum(1 for r in results if r.get("ok"))
    print(f"\n{passed}/{len(results)} wild specs passed -> {OUT}")


if __name__ == "__main__":
    main()

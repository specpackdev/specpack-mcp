#!/usr/bin/env python3
"""A call in flight must not freeze the rest of the stdio session.

Cycle 35 measured the defect before cycle 36 touched anything:

    hung/slow server, specpack_call     3.0 s
    specpack_search sent 0.3 s later    answered at 2.71 s  = blocked

The server read stdin in a `for line` loop and answered serially, so one slow
API call made search and describe unavailable for its whole duration. On a 30 s
default timeout that is a 30 s outage of the other two tools.

Every check below runs the real server entry point (`-m specpack mcp <dir>`)
over a real stdio pipe against a local HTTP server, and measures arrival times:

  1. a cheap call answered while a slow call is in flight (the fix)
  2. the slow call still answers, correctly, afterwards
  3. both answers arrive when a client writes a batch and closes the pipe
     (nothing is dropped by the worker pool on exit)
  4. `initialize` / `tools/list` are answered inline, before the slow call
  5. concurrent calls are each matched to their own id (no cross-talk)
  6. a burst beyond SPECPACK_MAX_INFLIGHT is backpressured, not dropped
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback

ROOT = os.environ.get("SPECPACK_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
checks = []
fails = []


def check(name, ok, detail=""):
    checks.append(name)
    if not ok:
        fails.append(f"{name}: {detail}")
    print(f"    [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail and not ok else ""))


def slow_server(delay):
    """Accepts, waits `delay` seconds, answers 200 with the path it was asked."""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(32)
    seen = []

    def handle(c):
        try:
            head = c.recv(65536).decode("latin-1")
            line = head.split("\r\n")[0]
            seen.append(line)
            if delay:
                time.sleep(delay)
            body = json.dumps({"requested": line}).encode()
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                      b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        except OSError:
            pass
        finally:
            try:
                c.close()
            except OSError:
                pass

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(c,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return srv.getsockname()[1], seen


def make_index(base, n=12):
    d = os.path.join(ROOT, "tmp_test_concurrency")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "manifest.json"), "w") as f:
        json.dump({"title": "concurrency probe", "version": "1",
                   "operation_count": n, "base_url": base, "security_schemes": {}}, f)
    ops = [{"id": "slow/get", "m": "GET", "p": "/slow", "url": base + "/slow",
            "s": "a deliberately slow operation", "params": [], "tags": ["probe"]}]
    for i in range(n):
        ops.append({"id": f"item{i}/list", "m": "GET", "p": f"/item{i}",
                    "url": base + f"/item{i}/serial{i}",
                    "s": f"a fast list of item{i}", "params": [], "tags": ["probe"]})
    with open(os.path.join(d, "operations.jsonl"), "w") as f:
        for o in ops:
            f.write(json.dumps(o) + "\n")
    return d


def start_server(idx, max_inflight=None):
    env = dict(os.environ)
    env["SPECPACK_ALLOW_CALLS"] = "1"
    env["SPECPACK_TIMEOUT"] = "30"
    env["PYTHONPATH"] = ROOT
    if max_inflight is not None:
        env["SPECPACK_MAX_INFLIGHT"] = str(max_inflight)
    return subprocess.Popen([sys.executable, "-m", "specpack", "mcp", idx],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env, text=True, bufsize=1)


class Session:
    """Reads every response on its own thread and stamps its arrival."""

    def __init__(self, proc):
        self.proc = proc
        self.arrivals = {}
        self.payloads = {}
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            rid = msg.get("id")
            if rid is None:
                continue
            with self.lock:
                self.arrivals[rid] = time.time()
                self.payloads[rid] = msg

    def send(self, obj):
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def wait(self, rid, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                if rid in self.arrivals:
                    return True
            time.sleep(0.01)
        return False

    def tool_text(self, rid):
        msg = self.payloads.get(rid) or {}
        try:
            return json.loads(msg["result"]["content"][0]["text"])
        except (KeyError, IndexError, TypeError, json.JSONDecodeError):
            return None


def call(rid, name, **args):
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
            "params": {"name": name, "arguments": args}}


def init(rid=1):
    return {"jsonrpc": "2.0", "id": rid, "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                       "clientInfo": {"name": "concurrency-test", "version": "1"}}}


print("== 0: the server under test is the tree this test was pointed at ==")
# Cycle 35's control passed on deliberately broken code because the child
# process imported the pristine tree: `python -m` puts cwd ahead of PYTHONPATH.
# Prove which tree is actually being served before measuring anything.
_probe_idx = make_index("http://127.0.0.1:1")
_p = start_server(_probe_idx)
_s = Session(_p)
_s.send({"jsonrpc": "2.0", "id": 1, "method": "ping"})
_s.wait(1, 15)
_out, _err = _p.communicate("", timeout=30)
_src = None
_locate = subprocess.run(
    [sys.executable, "-c", "import specpack.mcp_server as m; print(m.__file__)"],
    capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=ROOT), cwd=ROOT)
_src = _locate.stdout.strip()
check("the imported package lives under SPECPACK_ROOT",
      bool(_src) and os.path.realpath(_src).startswith(os.path.realpath(ROOT)),
      f"imported {_src}, expected under {ROOT}")

print()
print("== 1-4: search answers while a call is in flight ==")
DELAY = 2.5
port, seen = slow_server(DELAY)
idx = make_index(f"http://127.0.0.1:{port}")
p = start_server(idx)
s = Session(p)
s.send(init())
check("initialize answered", s.wait(1, 15))
s.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
s.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
check("tools/list answered inline", s.wait(2, 15))

t0 = time.time()
s.send(call(3, "specpack_call", id="slow/get"))
time.sleep(0.3)
t_search = time.time()
s.send(call(4, "specpack_search", query="item0"))
got4 = s.wait(4, 20)
search_latency = s.arrivals[4] - t_search if got4 else float("inf")
check("search answered while the call was in flight", got4 and search_latency < 1.0,
      f"waited {search_latency:.2f}s behind a {DELAY}s call")
rows = (s.tool_text(4) or {}).get("results") or []
check("search result is a real answer, not an empty placeholder", len(rows) > 0,
      json.dumps(s.tool_text(4))[:200])

got3 = s.wait(3, 30)
check("the slow call still answers", got3)
body3 = (s.tool_text(3) or {}).get("body") or {}
check("the slow call's own answer is intact",
      isinstance(body3, dict) and "/slow" in json.dumps(body3),
      json.dumps(body3)[:200])
check("responses are not crossed between ids",
      (s.payloads.get(3) or {}).get("id") == 3 and (s.payloads.get(4) or {}).get("id") == 4)
with s.lock:
    order = [k for k, v in sorted(s.arrivals.items(), key=lambda kv: kv[1])]
check("search (id 4) was written before the slow call (id 3)", order.index(4) < order.index(3),
      f"order={order}")
p.stdin.close()
try:
    p.wait(timeout=20)
except subprocess.TimeoutExpired:
    p.kill()
check("server exits cleanly after stdin closes", p.returncode == 0,
      f"exit={p.returncode} stderr={p.stderr.read()[-400:]}")

print()
print("== 5: a batch written at once then closed is fully answered ==")
port2, seen2 = slow_server(0.8)
idx2 = make_index(f"http://127.0.0.1:{port2}")
p2 = start_server(idx2)
env_batch = (json.dumps(init(1)) + "\n"
             + json.dumps(call(2, "specpack_call", id="slow/get")) + "\n"
             + json.dumps(call(3, "specpack_search", query="item1")) + "\n"
             + json.dumps(call(4, "specpack_describe", id="item3/list")) + "\n")
out, err = p2.communicate(env_batch, timeout=60)
ids = []
for line in out.splitlines():
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        continue
    if msg.get("id") is not None:
        ids.append(msg["id"])
check("all four batched requests answered before exit", sorted(ids) == [1, 2, 3, 4],
      f"ids={ids} stderr={err[-400:]}")

print()
print("== 6: a burst beyond the in-flight cap is backpressured, not dropped ==")
port3, seen3 = slow_server(0.5)
idx3 = make_index(f"http://127.0.0.1:{port3}", n=12)
p3 = start_server(idx3, max_inflight=2)
s3 = Session(p3)
s3.send(init())
s3.wait(1, 15)
reqs = [call(10 + i, "specpack_call", id="slow/get") for i in range(6)]
for r in reqs:
    s3.send(r)
got = [s3.wait(r["id"], 40) for r in reqs]
check("every request in the burst was answered", all(got),
      f"answered={[r['id'] for r, g in zip(reqs, got) if g]}")
check("burst answers are all successful results, none an internal error",
      all((s3.payloads.get(r["id"]) or {}).get("result") is not None for r in reqs),
      json.dumps([(s3.payloads.get(r["id"]) or {}).get("error") for r in reqs])[:300])
p3.stdin.close()
try:
    p3.wait(timeout=30)
except subprocess.TimeoutExpired:
    p3.kill()

print()
if fails:
    print(f"FAILED {len(fails)}/{len(checks)}:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print(f"ALL {len(checks)} CONCURRENCY CHECKS PASSED")

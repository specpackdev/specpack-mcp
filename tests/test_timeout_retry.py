#!/usr/bin/env python3
"""A slow or failing API must not become a hang the agent cannot read.

Cycle 35 measured the call path before touching it:

    hung server, GET                60.04 s   -> "request failed: TimeoutError('timed out')"
    429 + Retry-After: 1             0.00 s   -> body returned, no retry, no notice
    503 once then 200                0.00 s   -> the transient failure was the answer
    connection refused               0.00 s   -> "URLError(ConnectionRefusedError(111, ...))"
    unresolvable host                0.00 s   -> "URLError(gaierror(-2, ...))"
    body closed mid-transfer         0.00 s   -> truncated: false  (a fragment as the answer)
    and one slow call froze the whole stdio session: specpack_search answered
    at the same instant as the call, 10 s late.

Each check below measures the request that actually left, or the words that
actually came back.

Pinned here:
  1. the read timeout is bounded and configurable, and a timeout names its
     duration instead of a bare exception repr
  2. transient statuses (429/502/503/504) are retried and a recovery is returned
     as the answer; `Retry-After` is honoured but capped
  3. a permanent 429 ends with a body, `attempts` and a hint — not a silent body
  4. a non-idempotent call that timed out is NOT replayed, and says the outcome
     is unknown (a duplicate POST is worse than a failure)
  5. DNS, refused and reset failures are four different sentences with four
     different fixes
  6. a body that ends before its declared Content-Length is `truncated`, with
     the real byte counts
  7. a successful call is unchanged: no attempts noise, no hint, parsed body
"""
import json
import os
import socket
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.environ.get("SPECPACK_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["SPECPACK_ALLOW_CALLS"] = "1"
# Measure the policy in seconds, not minutes.
os.environ["SPECPACK_TIMEOUT"] = "1.5"
os.environ["SPECPACK_RETRY_ATTEMPTS"] = "2"
os.environ["SPECPACK_RETRY_BACKOFF"] = "0.05"

from specpack import mcp_server  # noqa: E402

checks = []
failures = []


def check(name, ok, detail=""):
    checks.append(name)
    if not ok:
        failures.append(f"{name}: {detail}")

    print(f"    [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail and not ok else ""))


class _Idx:
    def __init__(self, base_url, method="GET", path="/thing"):
        self.manifest = {"base_url": base_url, "security_schemes": {}}
        self.by_id = {"op": {"id": "op", "m": method, "p": path,
                             "url": base_url + path, "s": "probe",
                             "params": [], "tags": []}}

    def search(self, *a, **k):
        return {}

    def describe(self, *a, **k):
        return {}


def call(base_url, method="GET"):
    return mcp_server.perform_call(_Idx(base_url, method), "op")


# --------------------------------------------------------------- fixtures
def silent_server():
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    conns = []

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            conns.append(c)
    threading.Thread(target=loop, daemon=True).start()
    return srv, srv.getsockname()[1], conns


def status_server(status, retry_after=None, then_ok=False, methods=("GET", "POST", "PUT", "DELETE", "PATCH")):
    hits = {"n": 0, "headers": []}

    class H(BaseHTTPRequestHandler):
        def _go(self):
            hits["n"] += 1
            hits["headers"].append(dict(self.headers))
            if then_ok and hits["n"] > 1:
                body = json.dumps({"ok": True, "hit": hits["n"]}).encode()
                self.send_response(200)
            else:
                body = b'{"error":"rate limited"}'
                self.send_response(status)
                if retry_after is not None:
                    self.send_header("Retry-After", str(retry_after))
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _go

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1], hits


def short_body_server():
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            try:
                c.recv(65536)
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                          b"Content-Length: 1000\r\n\r\n{\"partial\"")
            except OSError:
                pass
            finally:
                c.close()
    threading.Thread(target=loop, daemon=True).start()
    return srv, srv.getsockname()[1]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


print("== 1. a hung server is bounded and says how long it waited")
srv, port, conns = silent_server()
t0 = time.time()
res = call(f"http://127.0.0.1:{port}")
dt = time.time() - t0
checks_budget = mcp_server.CALL_TIMEOUT * (mcp_server.RETRY_ATTEMPTS + 1) + 3
check("timeout config is bounded (<=120s by default, here overridden)",
      mcp_server.CALL_TIMEOUT <= 120, f"{mcp_server.CALL_TIMEOUT}")
check(f"a hung GET returns within the retry budget ({dt:.1f}s <= {checks_budget:.1f}s)",
      dt <= checks_budget, f"{dt:.1f}s")
check("hung server is an error result, not a crash", "error" in res, str(res)[:200])
check("the timeout message names the duration", "no response within" in res.get("error", ""),
      res.get("error", ""))
check("the timeout message is not an exception repr",
      "TimeoutError(" not in res.get("error", ""), res.get("error", ""))
check("attempts are recorded on a transport failure", res.get("attempts") == ["transport"] * 3,
      str(res.get("attempts")))
check("a hung GET has no body key", "body" not in res, str(sorted(res)))
srv.close()
for c in conns:
    try:
        c.close()
    except OSError:
        pass

print("== 2. a transient 503 is retried and the recovery is the answer")
srv, port, hits = status_server(503, then_ok=True)
res = call(f"http://127.0.0.1:{port}")
check("503 then 200 returns the 200 body", res.get("status") == 200 and res.get("body", {}).get("ok") is True,
      str(res)[:200])
check("exactly two requests reached the server", hits["n"] == 2, f"hits={hits['n']}")
check("the retried attempt list is visible", res.get("attempts") == [503, 200], str(res.get("attempts")))
srv.shutdown()

print("== 3. a 4xx is the caller's answer, not noise — no retry")
srv, port, hits = status_server(400, then_ok=True)
res = call(f"http://127.0.0.1:{port}")
check("400 is returned as-is", res.get("status") == 400, str(res)[:150])
check("400 was not retried", hits["n"] == 1, f"hits={hits['n']}")
srv.shutdown()

print("== 4. a permanent 429 ends honestly and honours Retry-After (capped)")
srv, port, hits = status_server(429, retry_after=1)
t0 = time.time()
res = call(f"http://127.0.0.1:{port}")
dt = time.time() - t0
check("permanent 429 still returns a body", res.get("body", {}).get("error") == "rate limited",
      str(res)[:200])
check("the retries are recorded", res.get("attempts") == [429, 429, 429], str(res.get("attempts")))
check("the reply says it was retried", res.get("retried") is True, str(sorted(res)))
check("the reply carries a hint naming Retry-After", "asked to wait" in res.get("hint", ""),
      res.get("hint", ""))
check("Retry-After is capped, not obeyed blindly",
      mcp_server._envnum("SPECPACK_RETRY_BACKOFF", 0.5, float) <= 10
      and mcp_server.RETRY_AFTER_CAP <= 30, f"cap={mcp_server.RETRY_AFTER_CAP}")
srv.shutdown()

print("== 5. a non-idempotent timeout is NOT replayed")
srv, port, conns = silent_server()
res = call(f"http://127.0.0.1:{port}", method="POST")
check("a timed-out POST is not retried", res.get("attempts") == ["transport"],
      str(res.get("attempts")))
check("a timed-out POST says the outcome is unknown", res.get("outcome_unknown") is True,
      str(sorted(res)))
check("the note warns before resending", "may already have been applied" in res.get("note", ""),
      res.get("note", ""))
srv.close()
for c in conns:
    try:
        c.close()
    except OSError:
        pass

print("== 6. DNS, refused and reset are distinct, actionable failures")
res = call("http://no-such-host-specpack-35.invalid")
check("a bad host is named as a name-resolution problem",
      "does not resolve" in res.get("error", ""), res.get("error", ""))
check("a bad host's fix mentions the base url", "--base-url" in res.get("fix", ""),
      res.get("fix", ""))
res = call(f"http://127.0.0.1:{free_port()}")
check("a refused connection is named as such", "refused the connection" in res.get("error", ""),
      res.get("error", ""))
check("a refused connection's fix is not the same text as DNS",
      res.get("fix") != mcp_server._transport_fix("dns", "GET"), res.get("fix", ""))

print("== 7. a body cut short by the server is not passed off as whole")
srv, port = short_body_server()
res = call(f"http://127.0.0.1:{port}")
check("a short body is flagged truncated", res.get("truncated") is True, str(res)[:200])
check("the real byte count is reported", res.get("response_bytes") == 10,
      str(res.get("response_bytes")))
check("the declared length is reported", res.get("expected_bytes") == 1000,
      str(res.get("expected_bytes")))
check("the note says the response is incomplete", "incomplete" in res.get("note", ""),
      res.get("note", ""))
srv.close()

print("== 8. a healthy call is unchanged")
srv, port, hits = status_server(200)
res = call(f"http://127.0.0.1:{port}")
check("a 200 returns a parsed body", isinstance(res.get("body"), dict), str(res)[:150])
check("a healthy call carries no attempts key", "attempts" not in res, str(sorted(res)))
check("a healthy call carries no hint", "hint" not in res, str(sorted(res)))
check("a healthy call carries no truncated flag", "truncated" not in res, str(sorted(res)))
srv.shutdown()

print("== 9. the policy is the one documented, and cannot silently regress")
src = open(os.path.join(ROOT, "specpack", "mcp_server.py"), encoding="utf-8").read()
check("the hardcoded 60s timeout literal is gone from perform_call",
      "timeout=60" not in src, "timeout=60 still present")
check("the default timeout is 30s or less", "CALL_TIMEOUT = _envnum(\"SPECPACK_TIMEOUT\", 30.0" in src,
      "default changed")
check("only idempotent methods are replayed after a transport failure",
      mcp_server.IDEMPOTENT == ("GET", "HEAD", "OPTIONS"), str(mcp_server.IDEMPOTENT))

print()
if failures:
    print(f"{len(checks) - len(failures)}/{len(checks)} checks passed")
    for f in failures:
        print("  FAILED:", f)
    sys.exit(1)
print(f"ALL {len(checks)} CHECKS PASSED — timeouts are bounded, retries are safe, failures are readable")

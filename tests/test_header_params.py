#!/usr/bin/env python3
"""A spec-declared header parameter must be sendable — and must not be dropped.

Why this exists: `describe` has always echoed header parameters
(`{"name": "Api-Key", "in": "header", "required": true}`), but `specpack_call`
had three slots — path_params, query, body — and no fourth. Measured in cycle 39
against a local server that records every header it receives, real stdio session:

    spec declares Api-Key + Api-Username, both required
    call with path_params only   -> 200 on the wire, header params that arrived: NONE
    call with an extra `headers` -> 200 on the wire, header params that arrived: NONE
                                    (the dispatcher accepted the argument and dropped it)

So the caller was told a header was required, could not send it, was not told
it had not been sent, and the API answered 200. Same class as cycles 37 (body
form) and 38 (query values): the request is not the one the spec documents, and
nothing in the answer says so.

The fix has two halves and both are checked here, because either half alone is a
different bug:
  * supply the header  -> it arrives, with the casing the spec declares
  * omit a required one -> refused before the round trip, naming the header
  * invent a header     -> refused, naming the ones that exist (never forwarded)

Every check reads the headers the server actually received.
"""
import json
import os
import pathlib
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from specpack.compile import compile_spec  # noqa: E402
from specpack.mcp_server import Index, perform_call, handle  # noqa: E402

fails = []
count = 0
SEEN = []


def check(ok, label, detail=""):
    global count
    count += 1
    if ok:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}  {detail}")
        fails.append(label)


class H(BaseHTTPRequestHandler):
    def _go(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        SEEN.append({"method": method, "path": self.path,
                     "headers": {k: v for k, v in self.headers.items()}})
        out = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        self._go("GET")

    def do_POST(self):
        self._go("POST")

    def log_message(self, *a):
        pass


def spec(with_auth, header_required=True):
    doc = {
        "openapi": "3.0.0",
        "info": {"title": "t", "version": "1"},
        "servers": [{"url": "http://127.0.0.1:PORT"}],
        "paths": {
            "/topic/{slug}": {
                "get": {
                    "operationId": "getTopic",
                    "parameters": [
                        {"name": "slug", "in": "path", "required": True,
                         "schema": {"type": "string"}},
                        {"name": "Api-Key", "in": "header", "required": header_required,
                         "schema": {"type": "string"}},
                        {"name": "Api-Username", "in": "header", "required": header_required,
                         "schema": {"type": "string"}},
                    ],
                    "responses": {"200": {"description": "ok"}},
                }
            },
            "/plain": {
                "get": {
                    "operationId": "plainGet",
                    "responses": {"200": {"description": "ok"}},
                }
            },
        },
    }
    if with_auth:
        doc["components"] = {"securitySchemes": {
            "api_key": {"type": "apiKey", "in": "header", "name": "X-Api-Key"}}}
        doc["security"] = [{"api_key": []}]
    return doc


def got_headers():
    h = {}
    for s in SEEN:
        for k, v in s["headers"].items():
            h[k] = v
    return h


def main():
    os.environ["SPECPACK_ALLOW_CALLS"] = "1"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="sp_hdr_"))
    for label, with_auth, req in (("plain", False, True),
                                  ("withauth", True, True),
                                  ("optional", False, False)):
        d = tmp / label
        sp = d / "spec.json"
        d.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps(spec(with_auth, req)).replace("PORT", str(port)))
        compile_spec(str(sp), str(d / "idx"))
    plain = Index(tmp / "plain" / "idx")
    withauth = Index(tmp / "withauth" / "idx")
    optional = Index(tmp / "optional" / "idx")

    # --- positive control FIRST: the header must be able to arrive at all.
    # A test for "it is not dropped" proves nothing until "it can be sent" is
    # shown working (the cycle-34 rule).
    SEEN.clear()
    r = perform_call(plain, "getTopic", {"slug": "x"},
                     caller_headers={"Api-Key": "k1", "Api-Username": "u1"})
    h = got_headers()
    check(r.get("status") == 200, "positive: call with headers answers 200", str(r)[:200])
    check(h.get("Api-Key") == "k1", "positive: Api-Key arrives with its value", str(h))
    check(h.get("Api-Username") == "u1", "positive: Api-Username arrives", str(h))

    # --- casing: HTTP names are case-insensitive, the spec's spelling is used
    SEEN.clear()
    perform_call(plain, "getTopic", {"slug": "x"},
                 caller_headers={"api-key": "k2", "API-USERNAME": "u2"})
    h = got_headers()
    check(h.get("Api-Key") == "k2", "casing: caller's lowercase name is sent as the spec spells it", str(h))
    check("api-key" not in h, "casing: the caller's own casing is not what goes out", str(h))

    # --- a required header that is missing must be refused, not sent
    SEEN.clear()
    r = perform_call(plain, "getTopic", {"slug": "x"})
    check("error" in r, "missing required header is refused", str(r)[:200])
    check("Api-Key" in (r.get("error") or ""), "refusal names the missing header", str(r)[:200])
    check(not SEEN, "missing required header never reaches the network", str(SEEN))

    # --- one of two supplied is still refused, and names only the other
    SEEN.clear()
    r = perform_call(plain, "getTopic", {"slug": "x"}, caller_headers={"Api-Key": "k1"})
    check("error" in r and "Api-Username" in r["error"],
          "partial headers refused, naming the absent one", str(r)[:200])
    check("Api-Key" not in (r.get("error") or "").split("parameter(s):")[-1].split(",")[0],
          "partial refusal does not accuse the header that was sent", str(r)[:200])
    check(not SEEN, "partial headers never reach the network", str(SEEN))

    # --- an undeclared header must be refused, never forwarded: otherwise this
    # slot becomes a way to set Host/Cookie/X-Forwarded-For past the spec
    SEEN.clear()
    r = perform_call(plain, "getTopic", {"slug": "x"},
                     caller_headers={"Api-Key": "k1", "Api-Username": "u1",
                                     "X-Forwarded-For": "1.2.3.4"})
    check("error" in r, "undeclared header is refused", str(r)[:200])
    check("X-Forwarded-For" in (r.get("error") or ""), "refusal names the offending header", str(r)[:200])
    check(not SEEN, "undeclared header is never forwarded", str(SEEN))
    check(r.get("declared_headers") == ["Api-Key", "Api-Username"],
          "refusal lists the headers that DO exist", str(r.get("declared_headers")))

    # --- an operation with no header params is unchanged by the new slot
    SEEN.clear()
    r = perform_call(plain, "plainGet")
    check(r.get("status") == 200, "operation without header params still works", str(r)[:150])
    SEEN.clear()
    r = perform_call(plain, "plainGet", caller_headers={"Api-Key": "k"})
    check("error" in r and not SEEN,
          "header sent to an operation that declares none is refused", str(r)[:200])

    # --- the declaration and the credential must not collide
    SEEN.clear()
    r = perform_call(withauth, "getTopic", {"slug": "x"},
                     caller_headers={"Api-Key": "k1", "Api-Username": "u1"})
    h = got_headers()
    check(r.get("status") == 200, "with apiKey auth: call still answers 200", str(r)[:200])
    check(h.get("Api-Key") == "k1", "with apiKey auth: header param arrives", str(h))

    # --- optional header params: omitting them must NOT refuse
    SEEN.clear()
    r = perform_call(optional, "getTopic", {"slug": "x"})
    check(r.get("status") == 200, "optional header omitted is not an error", str(r)[:200])
    check(bool(SEEN), "optional-header call still reaches the network", str(SEEN))

    # --- the tool contract must advertise the slot, or the caller cannot know
    resp = handle(plain, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    call_tool = [t for t in resp["result"]["tools"] if t["name"] == "specpack_call"][0]
    check("headers" in call_tool["inputSchema"]["properties"],
          "tools/list advertises the headers slot",
          str(list(call_tool["inputSchema"]["properties"])))

    # --- and the dispatcher must actually forward it (this is the half that was
    # missing: the argument was accepted and dropped)
    SEEN.clear()
    resp = handle(plain, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "specpack_call",
                                     "arguments": {"id": "getTopic",
                                                   "path_params": {"slug": "x"},
                                                   "headers": {"Api-Key": "k9",
                                                               "Api-Username": "u9"}}}})
    h = got_headers()
    check(h.get("Api-Key") == "k9", "dispatcher forwards headers to the wire", str(h))
    check(not resp["result"].get("isError"), "dispatcher call is not an error",
          str(resp)[:200])

    # --- a header value that is not a string must be sent as one, not as repr
    SEEN.clear()
    perform_call(plain, "getTopic", {"slug": "x"},
                 caller_headers={"Api-Key": 12345, "Api-Username": True})
    h = got_headers()
    check(h.get("Api-Key") == "12345", "int header value is sent as text", str(h))
    check(h.get("Api-Username") == "true", "bool header value is sent as true/false", str(h))

    srv.shutdown()
    print(f"\n{count - len(fails)}/{count} passed")
    if fails:
        print("FAILED:", fails)
        sys.exit(1)


if __name__ == "__main__":
    main()

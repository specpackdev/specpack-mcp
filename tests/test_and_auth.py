#!/usr/bin/env python3
"""Cycle 53 gate test: one OpenAPI `security` requirement naming SEVERAL schemes
means "satisfy all of them together", not "pick one of them".

Measured before the fix, on the wire (a local server recording what it got):
a spec requiring `X-Api-Key` AND `X-Client-Id` received only `X-Api-Key`, the
server answered 200, and the caller could not tell that the request was not the
one the spec documents. `_apply_auth` returned on the first scheme it could fill.

Every check here reads something that actually happened: the headers the local
server received, the JSON an MCP client got back, or the bytes of the index. No
check asserts on source text.
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
FAILS = []
RECEIVED = []


def check(name, cond, detail=""):
    if cond:
        print(f"PASS  {name}")
    else:
        FAILS.append(name)
        print(f"FAIL  {name}" + (f"  [{detail}]" if detail else ""))


class Rec(BaseHTTPRequestHandler):
    def _ok(self):
        RECEIVED.append({"method": self.command,
                         "path": self.path,
                         "headers": {k.lower(): v for k, v in self.headers.items()}})
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _ok
    do_POST = _ok

    def log_message(self, *a):
        pass


def start_server():
    srv = HTTPServer(("127.0.0.1", 0), Rec)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Two-key API", "version": "1.0"},
    "servers": [{"url": "http://127.0.0.1:PORT"}],
    "components": {"securitySchemes": {
        "apiKey": {"type": "apiKey", "in": "header", "name": "X-Api-Key"},
        "clientId": {"type": "apiKey", "in": "header", "name": "X-Client-Id"},
        "basicAuth": {"type": "http", "scheme": "basic"},
        "bearerAuth": {"type": "http", "scheme": "bearer"},
        "queryKey": {"type": "apiKey", "in": "query", "name": "api_key"},
    }},
    # root: one requirement, two schemes -> both required
    "security": [{"apiKey": [], "clientId": []}],
    "paths": {
        "/both": {"get": {"operationId": "bothHeaders",
                          "responses": {"200": {"description": "ok"}}}},
        "/one": {"get": {"operationId": "singleHeader",
                         "security": [{"apiKey": []}],
                         "responses": {"200": {"description": "ok"}}}},
        # header key AND a query key: two different SLOTS, not two headers
        "/slots": {"get": {"operationId": "headerAndQuery",
                           "security": [{"apiKey": [], "queryKey": []}],
                           "responses": {"200": {"description": "ok"}}}},
        # two alternatives, each one scheme: first satisfiable one wins
        "/alt": {"get": {"operationId": "twoAlternatives",
                         "security": [{"bearerAuth": []},
                                      {"apiKey": [], "clientId": []}],
                         "responses": {"200": {"description": "ok"}}}},
        # an AND-list whose parts cannot both be met by the same token
        "/mixed": {"get": {"operationId": "basicAndBearer",
                           "security": [{"basicAuth": [], "bearerAuth": []}],
                           "responses": {"200": {"description": "ok"}}}},
        "noauth": {},
        "/open": {"get": {"operationId": "noAuth",
                          "security": [],
                          "responses": {"200": {"description": "ok"}}}},
    },
}


def write_spec(tmp, port):
    doc = json.loads(json.dumps(SPEC).replace("PORT", str(port)))
    p = os.path.join(tmp, "spec.json")
    with open(p, "w") as f:
        json.dump(doc, f)
    return p


DRIVER = '''
import json, subprocess, sys
idx = sys.argv[1]
ops = sys.argv[2:]
p = subprocess.Popen([sys.executable, "-m", "specpack", "serve", idx],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE, text=True)
def send(o):
    p.stdin.write(json.dumps(o) + "\\n"); p.stdin.flush()
def read():
    line = p.stdout.readline()
    return json.loads(line) if line.strip() else None
send({"jsonrpc":"2.0","id":1,"method":"initialize","params":{
    "protocolVersion":"2024-11-05","capabilities":{},
    "clientInfo":{"name":"t53","version":"0"}}})
read()
send({"jsonrpc":"2.0","method":"notifications/initialized"})
out = {}
for op in ops:
    if op.startswith("describe:"):
        send({"jsonrpc":"2.0","id":7,"method":"tools/call","params":{
            "name":"specpack_describe","arguments":{"id":op.split(":",1)[1]}}})
        r = read()
        while r and r.get("id") != 7:
            r = read()
        out[op] = json.loads(r["result"]["content"][0]["text"])
        continue
    send({"jsonrpc":"2.0","id":9,"method":"tools/call","params":{
        "name":"specpack_call","arguments":{"id":op}}})
    r = read()
    while r and r.get("id") != 9:
        r = read()
    out[op] = json.loads(r["result"]["content"][0]["text"])
print(json.dumps(out))
p.terminate()
'''


def run_session(tmp, idx, ops, env_extra):
    drv = os.path.join(tmp, "drive.py")
    with open(drv, "w") as f:
        f.write(DRIVER)
    env = dict(os.environ)
    env.pop("SPECPACK_TOKEN", None)
    env.pop("SPECPACK_USER", None)
    env.pop("SPECPACK_PASSWORD", None)
    for k in list(env):
        if k.startswith("SPECPACK_") and k not in (
                "SPECPACK_ALLOW_CALLS", "SPECPACK_SAVE_DIR"):
            env.pop(k)
    env["SPECPACK_ALLOW_CALLS"] = "1"
    env.update(env_extra)
    r = subprocess.run([PY, drv, idx] + ops, capture_output=True, text=True,
                       cwd=HERE, env=env, timeout=180)
    if r.returncode != 0:
        raise RuntimeError(f"driver failed: {r.stderr[-800:]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


def main():
    srv, port = start_server()
    try:
        tmp = tempfile.mkdtemp(prefix="p53test_")
        spec = write_spec(tmp, port)
        idx = os.path.join(tmp, "idx")
        c = subprocess.run([PY, "-m", "specpack", "compile", spec, "-o", idx],
                           capture_output=True, text=True, cwd=HERE)
        check("spec compiles with an AND-list security requirement", c.returncode == 0,
              (c.stdout + c.stderr)[-300:])

        # ---- 1. describe spells the requirement so it cannot be misread ----
        d = run_session(tmp, idx, ["describe:bothHeaders", "describe:singleHeader",
                                   "describe:twoAlternatives", "describe:headerAndQuery",
                                   "describe:noAuth"], {})
        both = d["describe:bothHeaders"]
        # `security_schemes` is the document-wide scheme list by design; what
        # matters is that the per-op requirement does not contradict it.
        check("describe lists every scheme the document declares",
              {"apiKey", "clientId"} <= set(both.get("security_schemes") or {}),
              json.dumps(both.get("security_schemes")))
        # The root default IS this requirement, so no per-op `auth` field: it
        # would repeat what security_schemes already says. (Cost rule, cycle 17.)
        check("describe does not restate the root default as a per-op auth field",
              "auth" not in both, json.dumps(both.get("auth")))
        alt = d["describe:twoAlternatives"]
        # OpenAPI's own reading: the outer list is OR, each inner list is AND.
        # So `[["bearerAuth"], ["apiKey","clientId"]]` already says
        # "bearerAuth, or BOTH apiKey and clientId" — no new spelling needed.
        check("describe renders alternatives as inner (AND) lists",
              alt.get("auth") == [["bearerAuth"], ["apiKey", "clientId"]],
              json.dumps(alt.get("auth")))
        check("an AND-list is one alternative, not two",
              len(alt.get("auth") or []) == 2, json.dumps(alt.get("auth")))
        check("the AND-list keeps both of its names",
              ["apiKey", "clientId"] in (alt.get("auth") or []),
              json.dumps(alt.get("auth")))

        # ---- 2. the wire: an AND-list fills every slot ----
        RECEIVED.clear()
        r = run_session(tmp, idx, ["bothHeaders"],
                        {"SPECPACK_APIKEY": "key-abc", "SPECPACK_CLIENTID": "client-xyz"})
        check("call with both slots configured succeeds",
              r["bothHeaders"].get("status") == 200, json.dumps(r["bothHeaders"])[:300])
        got = RECEIVED[-1]["headers"] if RECEIVED else {}
        check("server received X-Api-Key", got.get("x-api-key") == "key-abc",
              json.dumps(got))
        check("server received X-Client-Id (this is the defect)",
              got.get("x-client-id") == "client-xyz", json.dumps(got))
        check("the two slots carried DIFFERENT values",
              got.get("x-api-key") != got.get("x-client-id"),
              f"{got.get('x-api-key')} / {got.get('x-client-id')}")

        # ---- 3. a missing slot is refused, not silently half-sent ----
        RECEIVED.clear()
        r = run_session(tmp, idx, ["bothHeaders"], {"SPECPACK_APIKEY": "key-abc"})
        res = r["bothHeaders"]
        check("a half-configured AND-list is refused before the wire",
              "error" in res and not RECEIVED, json.dumps(res)[:300])
        check("the refusal names the missing scheme",
              "clientId" in (res.get("error") or ""), json.dumps(res)[:300])
        check("the refusal says the credentials are required together",
              "together" in (res.get("error") or ""), json.dumps(res)[:300])
        check("the refusal names the env var to set",
              "SPECPACK_CLIENTID" in (res.get("fix") or ""), json.dumps(res)[:300])

        # A generic SPECPACK_TOKEN must not be spent twice as two different keys.
        RECEIVED.clear()
        r = run_session(tmp, idx, ["bothHeaders"], {"SPECPACK_TOKEN": "shared-tok"})
        res = r["bothHeaders"]
        check("one generic token does not satisfy a two-scheme requirement",
              "error" in res and not RECEIVED, json.dumps(res)[:300])

        # ---- 4. the single-scheme operation still uses the generic token ----
        RECEIVED.clear()
        r = run_session(tmp, idx, ["singleHeader"], {"SPECPACK_TOKEN": "tok-123"})
        got = RECEIVED[-1]["headers"] if RECEIVED else {}
        check("a one-scheme requirement still accepts SPECPACK_TOKEN",
              got.get("x-api-key") == "tok-123", json.dumps(got))

        # ---- 5. different SLOTS, not just different headers ----
        RECEIVED.clear()
        r = run_session(tmp, idx, ["headerAndQuery"],
                        {"SPECPACK_APIKEY": "h-key", "SPECPACK_QUERYKEY": "q-key"})
        got = RECEIVED[-1] if RECEIVED else {"headers": {}, "path": ""}
        check("header scheme landed in a header",
              got["headers"].get("x-api-key") == "h-key", json.dumps(got)[:300])
        check("query scheme landed in the query string",
              "api_key=q-key" in (got.get("path") or ""), got.get("path"))

        # ---- 6. alternatives are still alternatives ----
        RECEIVED.clear()
        r = run_session(tmp, idx, ["twoAlternatives"], {"SPECPACK_TOKEN": "bearer-tok"})
        got = RECEIVED[-1]["headers"] if RECEIVED else {}
        check("an operation with alternatives uses the first satisfiable one",
              got.get("authorization") == "Bearer bearer-tok", json.dumps(got))
        check("and does not also send the API key",
              "x-api-key" not in got, json.dumps(got))

        # ---- 7. basic + bearer together cannot be met by one token ----
        RECEIVED.clear()
        r = run_session(tmp, idx, ["basicAndBearer"], {"SPECPACK_TOKEN": "one-tok"})
        check("an AND-list of basic+bearer is refused rather than half-sent",
              "error" in r["basicAndBearer"] and not RECEIVED,
              json.dumps(r["basicAndBearer"])[:300])

        # ---- 8. no-auth operation is untouched ----
        RECEIVED.clear()
        r = run_session(tmp, idx, ["noAuth"],
                        {"SPECPACK_APIKEY": "key-abc", "SPECPACK_CLIENTID": "c"})
        got = RECEIVED[-1]["headers"] if RECEIVED else {}
        check("an operation declaring no auth receives no credential",
              "x-api-key" not in got and "x-client-id" not in got
              and "authorization" not in got, json.dumps(got))

        # ---- 8b. a PUBLIC endpoint under a security root stays callable ----
        # This is the regression this cycle introduced and the live-call test
        # caught: refusing an unauthenticated call to an operation that declares
        # a requirement breaks every public endpoint of every spec with a
        # document-level default (petstore's pet lookup answers without a key).
        RECEIVED.clear()
        r = run_session(tmp, idx, ["bothHeaders"], {})
        res = r["bothHeaders"]
        check("with NO credential configured, the call is attempted, not refused",
              res.get("status") == 200, json.dumps(res)[:300])
        got = RECEIVED[-1]["headers"] if RECEIVED else {}
        check("and it carries no credential at all",
              not any(k.startswith("x-") for k in got) and "authorization" not in got,
              json.dumps(got))

        # ---- 9. the index bytes carry the AND-list, not a flattened OR ----
        with open(os.path.join(idx, "operations.jsonl"), "rb") as f:
            raw = f.read()
        recs = [json.loads(l) for l in raw.decode().splitlines() if l.strip()]
        ids = {r["id"]: r for r in recs}
        with open(os.path.join(idx, "manifest.json")) as f:
            man = json.load(f)
        check("the root AND-list is stored as ONE alternative with both names",
              man.get("security", {}).get("alts") == [["apiKey", "clientId"]],
              json.dumps(man.get("security")))
        check("the operation inherits the root requirement (does not restate it)",
              "sec" not in ids["bothHeaders"],
              json.dumps(ids.get("bothHeaders", {}).get("sec")))
        check("the per-op alternatives are stored as written",
              ids["twoAlternatives"].get("sec", {}).get("alts")
              == [["bearerAuth"], ["apiKey", "clientId"]],
              json.dumps(ids.get("twoAlternatives", {}).get("sec")))
    finally:
        srv.shutdown()

    print()
    if FAILS:
        print(f"{len(FAILS)} check(s) FAILED: {FAILS}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

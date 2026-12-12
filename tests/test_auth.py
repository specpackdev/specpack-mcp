#!/usr/bin/env python3
"""The credential must be placed in the shape the operation declares.

Before this test existed, perform_call took the FIRST declared security scheme
and sent "Authorization: Bearer <token>" for anything that was not
apiKey-in-header. Measured over 45 published specs from apis.guru (594 real
operations), that was wrong four separate ways:

  * Stripe, the spec the headline benchmark rests on, declares basicAuth BEFORE
    bearerAuth. Setting SPECPACK_TOKEN for Stripe therefore sent Bearer and the
    request would have been refused. Picking the first scheme is not picking
    the right one.
  * 24 operations require http basic (twilio, adyen). A Bearer header cannot
    satisfy them at all.
  * 4 operations require the key as a QUERY parameter (mineskin). A header can
    never satisfy those.
  * 129 operations name a scheme other than the one declared first; the old
    code could only ever use the first.

A local server records exactly which header/query arrived, so each check is a
measurement of the request, not a reading of the code.
"""
import base64
import json
import os
import pathlib
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from specpack.compile import compile_spec  # noqa: E402
from specpack.mcp_server import Index, perform_call  # noqa: E402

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
    def _handle(self):
        SEEN.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}})
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _handle
    do_POST = _handle
    do_DELETE = _handle

    def log_message(self, *a):
        pass


SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "auth shapes", "version": "1"},
    "servers": [{"url": "PLACEHOLDER"}],
    # Deliberately ordered basicAuth FIRST, exactly like Stripe, so the old
    # "take the first scheme" logic sends the wrong thing here too.
    "components": {"securitySchemes": {
        "basicAuth": {"type": "http", "scheme": "basic"},
        "bearerAuth": {"type": "http", "scheme": "bearer"},
        "keyHeader": {"type": "apiKey", "in": "header", "name": "X-Api-Key"},
        "keyQuery": {"type": "apiKey", "in": "query", "name": "api_key"},
        "oauth": {"type": "oauth2",
                  "flows": {"clientCredentials": {"tokenUrl": "https://x/t", "scopes": {}}}},
    }},
    "paths": {
        "/bearer": {"get": {"operationId": "bearer_op", "summary": "bearer",
                            "security": [{"bearerAuth": []}],
                            "responses": {"200": {"description": "ok"}}}},
        "/basic": {"get": {"operationId": "basic_op", "summary": "basic",
                           "security": [{"basicAuth": []}],
                           "responses": {"200": {"description": "ok"}}}},
        "/hdr": {"get": {"operationId": "hdr_op", "summary": "apikey header",
                         "security": [{"keyHeader": []}],
                         "responses": {"200": {"description": "ok"}}}},
        "/qry": {"get": {"operationId": "qry_op", "summary": "apikey query",
                         "security": [{"keyQuery": []}],
                         "responses": {"200": {"description": "ok"}}}},
        "/oauth": {"get": {"operationId": "oauth_op", "summary": "oauth",
                           "security": [{"oauth": []}],
                           "responses": {"200": {"description": "ok"}}}},
        # root-level inheritance: no operation-level `security` at all
        "/inherit": {"get": {"operationId": "inherit_op", "summary": "root default",
                             "responses": {"200": {"description": "ok"}}}},
        # `security: []` means explicitly NO auth, not inherit
        "/open": {"get": {"operationId": "open_op", "summary": "no auth",
                          "security": [],
                          "responses": {"200": {"description": "ok"}}}},
        # two alternatives: basic OR bearer
        "/either": {"get": {"operationId": "either_op", "summary": "alternatives",
                            "security": [{"basicAuth": []}, {"bearerAuth": []}],
                            "responses": {"200": {"description": "ok"}}}},
        # an operation whose scheme is NOT the first declared one
        "/second": {"get": {"operationId": "second_op", "summary": "second scheme",
                            "security": [{"keyHeader": []}],
                            "responses": {"200": {"description": "ok"}}}},
    },
}
SPEC["security"] = [{"bearerAuth": []}]


def make_index(base):
    spec = json.loads(json.dumps(SPEC))
    spec["servers"] = [{"url": base}]
    d = tempfile.mkdtemp()
    f = pathlib.Path(d) / "auth.json"
    f.write_text(json.dumps(spec))
    out = tempfile.mkdtemp()
    compile_spec(str(f), out)
    return Index(out)


def call(idx, opid, q=None):
    SEEN.clear()
    r = perform_call(idx, opid, None, q, None)
    return r, (SEEN[0] if SEEN else None)


def main():
    print(f"specpack_call auth placement  ({sys.version.split()[0]})")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    idx = make_index(base)
    os.environ["SPECPACK_ALLOW_CALLS"] = "1"
    for k in ("SPECPACK_TOKEN", "SPECPACK_USER", "SPECPACK_PASSWORD"):
        os.environ.pop(k, None)

    try:
        print("[1] token configured, per-operation scheme honoured")
        os.environ["SPECPACK_TOKEN"] = "tok-123"

        r, seen = call(idx, "bearer_op")
        h = seen["headers"] if seen else {}
        check(h.get("authorization") == "Bearer tok-123",
              "bearer op receives a Bearer header", h.get("authorization"))

        r, seen = call(idx, "hdr_op")
        h = seen["headers"] if seen else {}
        check(h.get("x-api-key") == "tok-123",
              "apiKey-in-header op receives its own header name", h.get("x-api-key"))
        check("authorization" not in h,
              "apiKey-in-header op gets no Authorization header", h.get("authorization"))

        r, seen = call(idx, "qry_op")
        check(seen and "api_key=tok-123" in seen["path"],
              "apiKey-in-query op receives the key IN THE QUERY", seen and seen["path"])
        check(seen and "authorization" not in seen["headers"],
              "apiKey-in-query op gets no Authorization header", seen and seen["path"])

        r, seen = call(idx, "inherit_op")
        check(seen and seen["headers"].get("authorization") == "Bearer tok-123",
              "operation with no own security inherits the ROOT scheme",
              seen and seen["headers"].get("authorization"))

        r, seen = call(idx, "open_op")
        check(seen and "authorization" not in seen["headers"],
              "security: [] is honoured as NO auth (not as inherit)",
              seen and seen["headers"].get("authorization"))

        r, seen = call(idx, "oauth_op")
        check(seen and seen["headers"].get("authorization") == "Bearer tok-123",
              "oauth2 op gets the pre-obtained token as Bearer",
              seen and seen["headers"].get("authorization"))

        print("[2] basic auth needs its own credentials, not the token")
        r, seen = call(idx, "basic_op")
        check(isinstance(r, dict) and "error" in r,
              "http basic op refuses when only a token is set", str(r)[:160])
        check("SPECPACK_USER" in (r.get("fix") or ""),
              "the refusal names the variables to set", r.get("fix"))
        check(not SEEN, "no request was sent for the un-configurable basic op", SEEN)

        os.environ["SPECPACK_USER"] = "alice"
        os.environ["SPECPACK_PASSWORD"] = "s3cret"
        r, seen = call(idx, "basic_op")
        want = "Basic " + base64.b64encode(b"alice:s3cret").decode()
        check(seen and seen["headers"].get("authorization") == want,
              "http basic op receives Basic base64(user:password)",
              seen and seen["headers"].get("authorization"))

        r, seen = call(idx, "either_op")
        h = seen["headers"] if seen else {}
        check(h.get("authorization", "").startswith("Basic "),
              "alternatives prefer a shape we can actually satisfy", h.get("authorization"))

        r, seen = call(idx, "second_op")
        check(seen and seen["headers"].get("x-api-key") == "tok-123",
              "op naming the SECOND declared scheme uses that scheme",
              seen and seen["headers"].get("x-api-key"))

        print("[3] no credentials at all: call still goes out, unchanged")
        for k in ("SPECPACK_TOKEN", "SPECPACK_USER", "SPECPACK_PASSWORD"):
            os.environ.pop(k, None)
        r, seen = call(idx, "basic_op")
        check(seen is not None, "with no credentials the request is still sent", r)
        check(seen and "authorization" not in seen["headers"],
              "and it carries no invented Authorization header",
              seen and seen["headers"].get("authorization"))

        print("[4] the index carries the auth contract it was compiled from")
        man = json.load(open(os.path.join(idx.dir, "manifest.json"), encoding="utf-8"))
        check(man.get("security") == {"alts": [["bearerAuth"]]},
              "manifest records the root security", man.get("security"))
        rec = idx.by_id["open_op"]
        check(rec.get("sec") == {"none": True},
              "an operation's own security: [] is recorded as none", rec.get("sec"))
        rec = idx.by_id["inherit_op"]
        check("sec" not in rec,
              "an inheriting operation stores no per-op security (keeps the index small)",
              rec.get("sec"))
    finally:
        srv.shutdown()

    print(f"\n  RESULT: {count - len(fails)}/{count}")
    if fails:
        print("  FAILED:")
        for f in fails:
            print("   -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

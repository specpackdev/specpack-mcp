#!/usr/bin/env python3
"""A redirect must not hand the credential to a host the spec never named.

Cycle 34 measured this on the wire with two local servers, BEFORE any edit:
CPython's `HTTPRedirectHandler.redirect_request` copies every non-content header
onto the new request, so a 302 to a different host re-sent `X-API-Key`, `Cookie`
and `Authorization` to it. All three shapes arrived at the foreign host.

Why it matters: `specpack_call` is given a credential from the server's own
environment (SPECPACK_TOKEN / SPECPACK_USER+PASSWORD). A spec that names host A
cannot authorise sending that secret to host B — that is the API's redirect, or
an attacker's, and either way the credential is scoped to the origin the spec
declared.

Each check is a measurement of what a second local server ACTUALLY received, and
the first case is an attachment control: without it a "nothing arrived" result
would be vacuous, which is exactly how three earlier probes of mine lied.
"""
import json
import os
import pathlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["SPECPACK_ALLOW_CALLS"] = "1"
os.environ["SPECPACK_TOKEN"] = "SECRET-token-for-redirect-test"
os.environ["SPECPACK_USER"] = "u"
os.environ["SPECPACK_PASSWORD"] = "p"

from specpack.mcp_server import Index, perform_call  # noqa: E402

fails = []
count = 0
A_SEEN, B_SEEN = {}, {}


def check(ok, label, detail=""):
    global count
    count += 1
    if ok:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}  {detail}")
        fails.append(label)


def record(store, headers, tag):
    """Booleans only — never the secret, so redaction cannot mangle the evidence."""
    store.clear()
    store.update({
        tag + "_key": headers.get("X-API-Key") is not None,
        tag + "_cookie": headers.get("Cookie") is not None,
        tag + "_auth": headers.get("Authorization") is not None,
        tag + "_host": headers.get("Host"),
    })


class B(BaseHTTPRequestHandler):
    def do_GET(self):
        record(B_SEEN, self.headers, "B")
        body = json.dumps({"ok": True, "at": "B"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class A(BaseHTTPRequestHandler):
    target = ""

    def do_GET(self):
        record(A_SEEN, self.headers, "A")
        if self.path.startswith("/direct"):
            body = json.dumps({"ok": True, "at": "A"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/sameorigin302"):
            self.send_response(302)
            self.send_header("Location", f"/direct")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(302)
        self.send_header("Location", A.target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


def serve(h):
    s = ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def write_index(name, base, path, schemes, sec):
    d = pathlib.Path.home() / ".hermes/cache/scratch" / f"redir_{name}"
    d.mkdir(parents=True, exist_ok=True)
    manifest = {"title": "p", "operation_count": 1, "base_url": base,
                "security_schemes": schemes, "security": sec}
    op = {"i": 0, "id": "getThing", "m": "GET", "p": path, "url": base + path, "s": "x"}
    (d / "manifest.json").write_text(json.dumps(manifest))
    (d / "operations.jsonl").write_text(json.dumps(op) + "\n")
    return Index(str(d))


def main():
    b = serve(B)
    a = serve(A)
    A.target = f"http://localhost:{b.server_address[1]}/landed"
    base = f"http://127.0.0.1:{a.server_address[1]}"

    hsch = {"keyAuth": {"type": "apiKey", "in": "header", "param": "X-API-Key"}}
    csch = {"cookieAuth": {"type": "apiKey", "in": "cookie", "param": "sessionid"}}
    bsch = {"bearerAuth": {"type": "http", "scheme": "bearer"}}

    def sec(n):
        return {"alts": [[n]]}

    # --- attachment control: without this, every "nothing arrived" is vacuous
    A_SEEN.clear(); B_SEEN.clear()
    r = perform_call(write_index("ctl", base, "/direct", hsch, sec("keyAuth")), "getThing")
    check(A_SEEN.get("A_key") is True,
          "control: the apiKey IS attached on the first hop", str(A_SEEN))
    check(r.get("status") == 200, "control: the plain same-host call succeeds", str(r.get("status")))

    # --- the defect: cross-origin redirect must not carry the credential
    A_SEEN.clear(); B_SEEN.clear()
    r = perform_call(write_index("hdr", base, "/thing", hsch, sec("keyAuth")), "getThing")
    check(A_SEEN.get("A_key") is True,
          "header key is attached to the host the spec names", str(A_SEEN))
    check(not B_SEEN.get("B_key"),
          "header key does NOT reach the foreign host", str(B_SEEN))
    check(B_SEEN == {},
          "the foreign host received no request at all", str(B_SEEN))
    check("error" in r and "redirect" in json.dumps(r).lower(),
          "the refusal is reported, not silent", json.dumps(r)[:120])
    check(r.get("body") is None,
          "no body is passed off as the API's answer", str(r.get("body"))[:60])

    A_SEEN.clear(); B_SEEN.clear()
    r = perform_call(write_index("ck", base, "/thing", csch, sec("cookieAuth")), "getThing")
    check(A_SEEN.get("A_cookie") is True, "cookie key is attached on the first hop", str(A_SEEN))
    check(not B_SEEN.get("B_cookie"), "cookie key does NOT reach the foreign host", str(B_SEEN))

    A_SEEN.clear(); B_SEEN.clear()
    r = perform_call(write_index("br", base, "/thing", bsch, sec("bearerAuth")), "getThing")
    check(A_SEEN.get("A_auth") is True, "bearer is attached on the first hop", str(A_SEEN))
    check(not B_SEEN.get("B_auth"), "bearer does NOT reach the foreign host", str(B_SEEN))

    # --- same-origin redirect must keep working (the fix must not break 302s)
    A_SEEN.clear(); B_SEEN.clear()
    r = perform_call(write_index("same", base, "/sameorigin302", hsch, sec("keyAuth")), "getThing")
    check(r.get("status") == 200 and (r.get("body") or {}).get("at") == "A",
          "a same-origin 302 is still followed", json.dumps(r)[:120])
    check(A_SEEN.get("A_key") is True,
          "the credential survives a same-origin redirect", str(A_SEEN))

    print()
    print(f"checks: {count - len(fails)}/{count} passed")
    if fails:
        print("FAILED:", ", ".join(fails))
        sys.exit(1)
    print("REDIRECT CREDENTIAL CONTAINMENT VERIFIED")


if __name__ == "__main__":
    main()

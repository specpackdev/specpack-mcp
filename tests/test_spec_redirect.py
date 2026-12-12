#!/usr/bin/env python3
"""Cycle 52 — a spec reached through a redirect must resolve its refs at the
host that answered, not at the address the user typed.

Measured before this existed, on two local origins (A = the address typed,
B = the host that answers with 301):

    A. typed address IS the final host
       rc=0  operation_count=2  B received ['/paths/things.json', '/spec.json']

    B. typed address redirects to the final host
       rc=1  cannot fetch http://127.0.0.1:A/paths/things.json: HTTP 404
       A received ['/paths/things.json', '/start.json']

The same document compiled or died depending on the spelling of the address,
and the failure message was about a file that exists — at the host that
answered. OpenAPI publishes specs split across files (`paths/pets.yaml`) and
real hosts redirect (http->https, a CDN, a moved docs tree), so this is the
ordinary case, not an exotic one.

Every check drives the real CLI as a subprocess, because that is where the
reader met it. Two servers on two ports: same host, different origin.
"""
import hashlib
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PY = sys.executable

# The document that the redirect finally serves: split across files.
SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Redirected Split API", "version": "2.1.0"},
    "servers": [{"url": "https://api.example.com"}],
    "paths": {"/things": {"$ref": "paths/things.json"}},
}
THINGS = {
    "get": {
        "operationId": "listThings",
        "summary": "List things",
        "responses": {"200": {"description": "ok"}},
    },
    "post": {
        "operationId": "createThing",
        "summary": "Create a thing",
        "responses": {"201": {"description": "created"}},
    },
}
# A relative $ref target that exists ONLY at the host that answered.
ONLY_AT_B = {"Thing": {"type": "object", "properties": {"id": {"type": "string"}}}}

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  " + str(detail)[:300]) if detail and not cond else ""))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Server:
    """A tiny file server whose hits are recorded, with explicit routes."""

    def __init__(self, files, routes=None):
        self.files = files
        self.routes = routes or {}
        self.hits = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits.append(self.path)
                if self.path in outer.routes:
                    status, headers = outer.routes[self.path]
                    payload = b""
                    self.send_response(status)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                path = os.path.join(outer.files, self.path.lstrip("/").split("?")[0])
                if os.path.isfile(path):
                    payload = open(path, "rb").read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def stop(self):
        self.httpd.shutdown()


def run(args, cwd, pypath=ROOT):
    env = dict(os.environ)
    env["PYTHONPATH"] = pypath
    p = subprocess.run([PY, "-m", "specpack"] + args, cwd=cwd, env=env,
                       capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout, p.stderr


def manifest_of(directory):
    path = os.path.join(directory, "manifest.json")
    if not os.path.isfile(path):
        return {}
    return json.load(open(path))


def main():
    tmp = tempfile.mkdtemp(prefix="sp52_")
    # B: the real home of the document. Split layout, refs here only.
    b_dir = os.path.join(tmp, "b")
    os.makedirs(os.path.join(b_dir, "paths"))
    json.dump(SPEC, open(os.path.join(b_dir, "spec.json"), "w"))
    json.dump(THINGS, open(os.path.join(b_dir, "paths", "things.json"), "w"))
    json.dump(ONLY_AT_B, open(os.path.join(b_dir, "components.json"), "w"))
    # A: the address the user typed. Contains NOTHING but redirects.
    a_dir = os.path.join(tmp, "a")
    os.makedirs(a_dir)

    srv_b = Server(b_dir)
    srv_a = Server(a_dir, routes={
        "/start.json": (301, {"Location": f"http://127.0.0.1:{srv_b.port}/spec.json"}),
        "/loop.json": (302, {"Location": "/loop.json"}),
        # A CHAIN: A -> B's /hop.json -> B's /spec.json. The middle hop is a
        # ref target's own redirect, which resolves refs one hop too early if
        # the final address is not recorded for it.
        "/chain.json": (302, {"Location": f"http://127.0.0.1:{srv_b.port}/hop.json"}),
    })
    json.dump({"$ref": "spec.json"}, open(os.path.join(b_dir, "hop.json"), "w"))
    # A path item reached through a $ref that ITSELF redirects, and which pulls
    # one more relative file from the directory that answered. If the final
    # address of a ref target is not recorded, that second ref resolves at the
    # pre-redirect path and the build finds 0 operations.
    os.makedirs(os.path.join(b_dir, "sub"), exist_ok=True)
    json.dump({
        "openapi": "3.0.3",
        "info": {"title": "Nested Redirect API", "version": "3.0.0"},
        "servers": [{"url": "https://api.example.com"}],
        "paths": {"/nested": {"$ref": "moved-item.json"}},
    }, open(os.path.join(b_dir, "nested.json"), "w"))
    srv_b.routes["/moved-item.json"] = (302, {"Location": "/sub/item.json"})
    json.dump({"$ref": "get.json"}, open(os.path.join(b_dir, "sub", "item.json"), "w"))
    json.dump({"get": {"operationId": "getNested", "summary": "Get nested",
                       "responses": {"200": {"description": "ok"}}}},
              open(os.path.join(b_dir, "sub", "get.json"), "w"))
    # A document that redirects to a *file inside a subdirectory* of B, so a
    # ref resolved against the typed address would look for it at A's root.
    srv_a.routes["/moved.json"] = (
        302, {"Location": f"http://127.0.0.1:{srv_b.port}/paths/../spec.json"})

    try:
        # --- control: the same document, typed at its real home -------------
        srv_b.hits.clear()
        rc_a, out_a, err_a = run(["compile", f"{srv_b.base}/spec.json", "-o", "ctl"], tmp)
        ctl = manifest_of(os.path.join(tmp, "ctl"))
        check("control: document at its own address compiles",
              rc_a == 0 and ctl.get("operation_count") == 2, f"rc={rc_a} err={err_a[:300]}")
        check("control: the split ref was fetched where it lives",
              "/paths/things.json" in srv_b.hits, str(srv_b.hits))
        check("control: no 'redirects to' note",
              "redirects to" not in out_a, out_a[:200])

        # --- the defect: same document, reached through a redirect ----------
        srv_a.hits.clear()
        srv_b.hits.clear()
        rc_b, out_b, err_b = run(["compile", f"{srv_a.base}/start.json", "-o", "red"], tmp)
        red = manifest_of(os.path.join(tmp, "red"))
        check("redirected document compiles", rc_b == 0,
              f"rc={rc_b} err={err_b[:400]}")
        check("redirected compile yields the same operation count",
              red.get("operation_count") == ctl.get("operation_count"),
              f"{red.get('operation_count')} != {ctl.get('operation_count')}")
        check("redirected compile yields the same operations",
              open(os.path.join(tmp, "red", "operations.jsonl")).read()
              == open(os.path.join(tmp, "ctl", "operations.jsonl")).read())
        check("source_sha256 is identical: the same bytes were compiled",
              red.get("source_sha256") == ctl.get("source_sha256"),
              f"{red.get('source_sha256')} != {ctl.get('source_sha256')}")

        # The heart of it: the ref must have gone to the host that answered.
        check("relative $ref was fetched from the host that answered",
              "/paths/things.json" in srv_b.hits, str(srv_b.hits))
        check("the typed host was asked for the ref instead (the old defect)",
              "/paths/things.json" not in srv_a.hits, str(srv_a.hits))
        check("the typed host was asked only for what the user typed",
              sorted(set(srv_a.hits)) == ["/start.json"], str(srv_a.hits))

        # --- the redirect is reported, not silently absorbed ----------------
        check("a redirect is named in the output", "redirects to" in out_b, out_b[:300])
        check("the note names the address that answered",
              f"127.0.0.1:{srv_b.port}/spec.json" in out_b, out_b[:300])
        check("the note does not claim a local file", "spec file not found" not in err_b,
              err_b[:300])

        # --- a redirect chain: the middle hop is a ref target ----------------
        srv_a.hits.clear()
        srv_b.hits.clear()
        rc_h, out_h, err_h = run(["compile", f"{srv_a.base}/chain.json", "-o", "chain"], tmp)
        chain = manifest_of(os.path.join(tmp, "chain"))
        check("a redirect chain to a $ref document compiles",
              rc_h == 0 and chain.get("operation_count") == 2,
              f"rc={rc_h} err={err_h[:400]}")
        check("a chain compiles the same bytes as the control",
              chain.get("source_sha256") == ctl.get("source_sha256"),
              f"{chain.get('source_sha256')} != {ctl.get('source_sha256')}")
        check("a chain resolves refs at the last hop that answered",
              "/paths/things.json" in srv_b.hits, str(srv_b.hits))

        # --- a $ref target that itself redirects, then refs again -----------
        srv_b.hits.clear()
        rc_n, out_n, err_n = run(["compile", f"{srv_b.base}/nested.json", "-o", "nested"], tmp)
        nested = manifest_of(os.path.join(tmp, "nested"))
        check("a redirecting $ref target compiles",
              rc_n == 0 and nested.get("operation_count") == 1,
              f"rc={rc_n} err={err_n[:400]}")
        check("a redirecting $ref target's own ref is resolved where it answered",
              "/sub/get.json" in srv_b.hits, str(srv_b.hits))
        if rc_n == 0:
            recs = [json.loads(l) for l in
                    open(os.path.join(tmp, "nested", "operations.jsonl")) if l.strip()]
            check("the nested operation is the one that was fetched",
                  any(r.get("id") == "getNested" for r in recs), str(recs[:1])[:300])

        # --- a redirect to a path that needs normalising --------------------
        rc_c, out_c, err_c = run(["compile", f"{srv_a.base}/moved.json", "-o", "moved"], tmp)
        moved = manifest_of(os.path.join(tmp, "moved"))
        check("a redirect to a dotted path still compiles",
              rc_c == 0 and moved.get("operation_count") == 2,
              f"rc={rc_c} err={err_c[:300]}")

        # --- a loop must still be an error, and say so ----------------------
        rc_l, out_l, err_l = run(["compile", f"{srv_a.base}/loop.json", "-o", "loop"], tmp)
        check("a redirect loop fails", rc_l == 1, f"rc={rc_l} out={out_l[:200]}")
        check("a redirect loop is named as a redirect problem",
              "redirect" in err_l.lower(), err_l[:300])

        # --- a local file is never affected --------------------------------
        local = os.path.join(tmp, "local.json")
        json.dump(SPEC, open(local, "w"))
        os.makedirs(os.path.join(tmp, "paths"), exist_ok=True)
        json.dump(THINGS, open(os.path.join(tmp, "paths", "things.json"), "w"))
        rc_d, out_d, err_d = run(["compile", "local.json", "-o", "loc"], tmp)
        loc = manifest_of(os.path.join(tmp, "loc"))
        check("a local split spec still compiles", rc_d == 0 and loc.get("operation_count") == 2,
              f"rc={rc_d} err={err_d[:300]}")
        check("no network was touched for a local file",
              srv_a.hits.count("/local.json") == 0 and "/local.json" not in srv_b.hits)
        check("a local manifest hash is the file's hash",
              loc.get("source_sha256")
              == hashlib.sha256(open(local, "rb").read()).hexdigest()[:16],
              str(loc.get("source_sha256")))
    finally:
        srv_a.stop()
        srv_b.stop()
        shutil.rmtree(tmp, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

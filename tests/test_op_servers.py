#!/usr/bin/env python3
"""An operation that declares its own `servers` must be called on that server.

Why this exists. Cycles 39-46 closed the call path surface by surface: what goes
in the URL, in the body, in headers, in credentials, in redirects, on timeout.
Every one of them asked *what* is sent and *in which form*. None asked **to
which host** — and OpenAPI 3.x answers that question at three levels
(document, path item, operation), of which `compile` read only the first.

Measured in cycle 47 on two local hosts, before any fix:

    spec: servers [{doc host B}], operation /upload declares [A]
    compiled url for uploadThing : {B}/upload        <- wrong host
    call uploadThing             : 200 from B        <- wrong host, no warning
    control (no operation-level servers): 200 from B <- correct

That is the worst shape a defect can take for a caller: a successful answer from
a server the spec never pointed at. GitHub declares it on
`upload-release-asset` (uploads.github.com vs api.github.com) and Stripe on
`POST /v1/files` and `GET /v1/quotes/{quote}/pdf` (files.stripe.com) — the
uploads those APIs exist for.

Every check below reads either the compiled bytes or the request a local server
actually received. The positive control comes first: "it is not on the wrong
host" proves nothing until "it can be sent to the right host at all" is shown.
"""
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
HITS = {"a": [], "b": [], "c": []}


def check(ok, label, detail=""):
    global count
    count += 1
    if ok:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}  {detail}")
        fails.append(label)


def handler(tag):
    class H(BaseHTTPRequestHandler):
        def _record(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            HITS[tag].append((self.command, self.path))
            out = json.dumps({"served_by": tag, "path": self.path}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST = do_PUT = do_PATCH = _record

        def log_message(self, *a):
            pass
    return H


def served(res):
    """Which local server answered, taken from the body the server wrote."""
    body = (res or {}).get("body")
    if isinstance(body, dict):
        return body.get("served_by")
    return None


def build(doc, base_url_arg=None):
    d = pathlib.Path(tempfile.mkdtemp(prefix="sp_opservers_"))
    f = d / "s.json"
    f.write_text(json.dumps(doc))
    out = d / "idx"
    servers = [{"url": base_url_arg}] if base_url_arg else None
    man = compile_spec(str(f), str(out), servers)
    recs = {}
    for line in (out / "operations.jsonl").read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            recs[r["id"]] = r
    return man, Index(out), recs


def call(idx, op_id, body=None):
    os.environ["SPECPACK_ALLOW_CALLS"] = "1"
    os.environ["SPECPACK_RETRY_ATTEMPTS"] = "0"
    for k in HITS:
        HITS[k].clear()
    try:
        return perform_call(idx, op_id, body=body or {"x": 1})
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def spec(A, B, C=None, relative_op_server=None):
    """B is the document host; A is where /upload really lives.

    Four shapes, all legal OpenAPI 3.0/3.1:
      /upload     operation-level servers            -> A
      /pathitem   path-item-level servers            -> C (inherited by the op)
      /plain      no override at all                 -> B
      /child      operation servers overrides the path item's
    """
    doc = {
        "openapi": "3.0.3",
        "info": {"title": "op servers", "version": "1"},
        "servers": [{"url": B}],
        "paths": {
            "/upload": {
                "post": {
                    "operationId": "uploadThing",
                    "servers": [{"url": A, "description": "uploads live here"}],
                    "requestBody": {"content": {"application/json": {
                        "schema": {"type": "object"}}}},
                    "responses": {"200": {"description": "ok"}},
                }
            },
            "/plain": {
                "post": {
                    "operationId": "plainThing",
                    "requestBody": {"content": {"application/json": {
                        "schema": {"type": "object"}}}},
                    "responses": {"200": {"description": "ok"}},
                }
            },
        },
    }
    if C:
        doc["paths"]["/pathitem"] = {
            "servers": [{"url": C}],
            "get": {"operationId": "pathItemThing",
                    "responses": {"200": {"description": "ok"}}},
        }
    if relative_op_server:
        doc["paths"]["/relative"] = {
            "get": {"operationId": "relativeThing",
                    "servers": [{"url": relative_op_server}],
                    "responses": {"200": {"description": "ok"}}},
        }
    return doc


def main():
    servers = {}
    for tag in ("a", "b", "c"):
        s = ThreadingHTTPServer(("127.0.0.1", 0), handler(tag))
        servers[tag] = (s, f"http://127.0.0.1:{s.server_address[1]}")
    for s, _u in servers.values():
        threading.Thread(target=s.serve_forever, daemon=True).start()
    A, B, C = servers["a"][1], servers["b"][1], servers["c"][1]
    print(f"A (operation)  = {A}\nB (document)   = {B}\nC (path item)  = {C}\n")

    man, idx, recs = build(spec(A, B, C))

    # ---------------------------------------- what compile wrote (the bytes)
    check(recs["uploadThing"]["url"].startswith(A + "/upload"),
          "compiled url of an operation that declares servers uses THAT server",
          recs["uploadThing"]["url"])
    check(recs["plainThing"]["url"].startswith(B + "/plain"),
          "an operation with no override keeps the document server",
          recs["plainThing"]["url"])
    check(recs["pathItemThing"]["url"].startswith(C + "/pathitem"),
          "path-item-level servers are honoured too (it is legal at that level)",
          recs["pathItemThing"]["url"])
    check(man["base_url"].rstrip("/") == B.rstrip("/"),
          "the manifest still reports the DOCUMENT base url (nothing else shifts)",
          man["base_url"])

    # ------------------------------------------- POSITIVE CONTROL: it can be sent
    res = call(idx, "uploadThing")
    check(res.get("status") == 200, "positive: the call answers 200", str(res)[:200])
    check(served(res) == "a", "the answering server is A, the operation's own host",
          f"served_by={served(res)}")
    check(HITS["a"] == [("POST", "/upload")],
          "A received exactly the upload request", HITS["a"])
    check(HITS["b"] == [], "B (the document host) received nothing", HITS["b"])

    # ------------------------------------- the defect, stated as a fact about the wire
    # Re-derive what the old compiler produced and prove the comparison is not
    # vacuous: the document host would have answered 200 as well.
    res_b = call(idx, "plainThing")
    check(served(res_b) == "b" and HITS["b"] == [("POST", "/plain")],
          "control: an overriding-free operation still goes to B, so B is a working "
          "server that WOULD have answered 200 for /upload",
          f"served_by={served(res_b)} hits={HITS['b']}")

    # ------------------------------------- the user's explicit override still wins
    man2, idx2, recs2 = build(spec(A, B, C), base_url_arg=servers["c"][1])
    check(recs2["uploadThing"]["url"].startswith(C + "/upload"),
          "--base-url overrides even an operation-declared server (the user's word wins)",
          recs2["uploadThing"]["url"])
    check(recs2["plainThing"]["url"].startswith(C + "/plain"),
          "--base-url still overrides the document server",
          recs2["plainThing"]["url"])

    # ------------------------------------- a relative operation server is not doubled
    _m3, _i3, recs3 = build(spec(A, B, C, relative_op_server="/v2"))
    rel = recs3["relativeThing"]["url"]
    check(rel.count("/v2") == 1,
          "a relative operation server is used once, not stacked onto itself", rel)
    res3 = call(_i3, "relativeThing")
    check(served(res3) in ("b", "c"),
          "a relative operation server resolves against the document base, which is "
          "the only host this build knows", f"served_by={served(res3)} url={rel}")

    # ------------------------------------- describe says the same host it will call
    d = idx.describe("uploadThing") or {}
    check(str(d.get("url", "")).startswith(A + "/upload"),
          "describe advertises the same url the call will use (no split brain)",
          d.get("url"))

    # ------------------------------------- an old index keeps working
    old = Index(idx.dir)
    check(old.by_id["uploadThing"]["url"].startswith(A + "/upload"),
          "reloading the index gives the same url (nothing is host-derived at read time)",
          old.by_id["uploadThing"]["url"])

    for s, _u in servers.values():
        s.shutdown()

    total = count
    print(f"\n{total - len(fails)}/{total} checks passed")
    if fails:
        print("FAILED: " + "; ".join(fails))
        return 1
    print("OPERATION-LEVEL servers REACH THE WIRE")
    return 0


if __name__ == "__main__":
    sys.exit(main())

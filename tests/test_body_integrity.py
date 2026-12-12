#!/usr/bin/env python3
"""specpack_call must never present a partial body as if it were the response.

Why this exists: perform_call read at most 200,000 bytes, then json.loads failed
on the cut JSON and fell back to `raw[:4000]`. A 730 KB list endpoint therefore
came back to the agent as {"status": 200, "body": "<4000 chars, cut mid-object>"}
— identical in shape to a genuine small non-JSON response, with no flag, no byte
count and no hint. An agent would then act on a fragment of a list as if it were
the whole list. Probed and reproduced before the fix.

Three behaviours are pinned here:
  1. a body over the cap  -> no `body`, `truncated: true`, real byte count, hint
  2. a body under the cap -> full parse, and NO false `truncated` flag
  3. non-JSON under the cap -> body_preview plus a note, never a bare string
     masquerading as `body`

The server is local so the byte boundary is exact.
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
from specpack.mcp_server import MAX_BODY, Index, perform_call  # noqa: E402

fails = []
count = 0


def check(ok, label, detail=""):
    global count
    count += 1
    if ok:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}  {detail}")
        fails.append(label)


# Bodies are served from ROUTES so one server answers all three cases.
ROUTES = {}


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body, ctype = ROUTES.get(self.path, (b"{}", "application/json"))
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def make_index(base):
    spec = {
        "openapi": "3.0.0",
        "info": {"title": "bodies", "version": "1"},
        "servers": [{"url": base}],
        "paths": {
            "/big": {"get": {"operationId": "getBig", "summary": "big",
                             "responses": {"200": {"description": "ok"}}}},
            "/small": {"get": {"operationId": "getSmall", "summary": "small",
                               "responses": {"200": {"description": "ok"}}}},
            "/text": {"get": {"operationId": "getText", "summary": "text",
                              "responses": {"200": {"description": "ok"}}}},
            "/limit": {"get": {"operationId": "getLimit", "summary": "limit",
                               "responses": {"200": {"description": "ok"}}}},
        },
    }
    d = tempfile.mkdtemp()
    f = pathlib.Path(d) / "bodies.json"
    f.write_text(json.dumps(spec))
    out = tempfile.mkdtemp()
    compile_spec(str(f), out)
    return Index(out)


def op_by_path(idx, path):
    return next(r for r in idx.ops if r["p"] == path)


def main():
    print(f"specpack_call response integrity  ({sys.version.split()[0]})")

    big = {"items": [{"id": i, "text": "x" * 60} for i in range(6000)]}
    ROUTES["/big"] = (json.dumps(big).encode(), "application/json")
    ROUTES["/small"] = (json.dumps({"ok": True, "n": 3}).encode(), "application/json")
    ROUTES["/text"] = (b"<html><body>" + b"hello " * 100 + b"</body></html>", "text/html")

    # Exactly one byte over the cap: the tightest possible boundary.
    exact = json.dumps({"pad": "y" * (MAX_BODY - 20)})
    exact = exact[:-1] + "z" * (MAX_BODY + 1 - len(exact)) + "}"
    exact = exact.encode()
    ROUTES["/limit"] = (exact, "application/json")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    idx = make_index(base)
    os.environ["SPECPACK_ALLOW_CALLS"] = "1"

    try:
        # ---------------------------------------------------------- 1. oversize
        print(f"[1] body far over the {MAX_BODY}-byte cap")
        res = perform_call(idx, op_by_path(idx, "/big")["id"])
        check(res.get("status") == 200, "status still reported as 200", res.get("status"))
        check("body" not in res,
              "no `body` key — a fragment is never called the body", list(res))
        check(res.get("truncated") is True, "truncated is explicitly true", res.get("truncated"))
        check(isinstance(res.get("response_bytes"), int) and
              res["response_bytes"] > MAX_BODY,
              "real response size reported", res.get("response_bytes"))
        check(isinstance(res.get("body_preview"), str) and len(res["body_preview"]) > 0,
              "a preview is offered, clearly named", type(res.get("body_preview")).__name__)
        check(isinstance(res.get("hint"), str) and "page" in res["hint"].lower(),
              "hint tells the caller to page/narrow", res.get("hint", "")[:80])
        check("Traceback" not in json.dumps(res), "no traceback in the payload")

        # -------------------------------------------------- 2. exactly over cap
        print("[2] body exactly one byte over the cap")
        res = perform_call(idx, op_by_path(idx, "/limit")["id"])
        check(res.get("truncated") is True,
              "one byte over is still detected as truncated", len(exact))
        check("body" not in res, "no body key at the boundary", list(res))

        # -------------------------------------------------------- 3. under cap
        print("[3] ordinary small JSON body")
        res = perform_call(idx, op_by_path(idx, "/small")["id"])
        check(res.get("body") == {"ok": True, "n": 3},
              "small body parses to the real object", res.get("body"))
        check("truncated" not in res,
              "no false `truncated` flag on a complete body", list(res))
        check("body_preview" not in res, "no preview when the body is complete", list(res))

        # ------------------------------------------------------- 4. non-JSON
        print("[4] non-JSON body under the cap")
        res = perform_call(idx, op_by_path(idx, "/text")["id"])
        check("body" not in res,
              "raw text is not dressed up as `body`", list(res))
        check(isinstance(res.get("body_preview"), str),
              "raw text arrives as body_preview", type(res.get("body_preview")).__name__)
        check(isinstance(res.get("note"), str) and "not valid JSON" in res["note"],
              "a note explains why there is no parsed body", res.get("note", "")[:90])
    finally:
        srv.shutdown()

    print(f"\n{count - len(fails)}/{count} passed")
    if fails:
        print("FAILED: " + "; ".join(fails))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

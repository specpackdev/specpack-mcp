#!/usr/bin/env python3
"""Query values must reach the API with their values, not just their names.

Why this exists: `perform_call` built the query with
`urllib.parse.urlencode(q, doseq=True)`. For a scalar and for a list of scalars
that is correct. For a mapping it is silently destructive, because `doseq`
iterates a dict too. Measured on the wire before the fix, against a local server
that records the request line:

    passed {"expand": ["customer", "invoice"]}   -> /list?expand=customer&expand=invoice
    passed {"filter": {"status": "active", ...}} -> /obj?filter=status&filter=kind
                                                    ^ the values are gone

The API answers 200, the tool reports the response, and the caller has no way to
know the filter it sent was replaced by the filter's *key names*. Measured over
the specs on this box: 295 array- and 21 object-typed query parameters, and 366
parameters declared `style: deepObject` in Stripe alone — the spec the published
benchmark rests on. `compile` keeps only name/in/required/type, so the declared
style never reaches the caller; the encoder therefore uses the OpenAPI default
for `style: form` + `explode: true` and says so in `query_encoding` when the
value was an object, because that is the case where the convention is a guess.

Every check below reads the request line the server actually received.
"""
import json
import os
import pathlib
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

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
    def do_GET(self):
        SEEN.append(self.path)
        out = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def build(base):
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "q", "version": "1"},
        "servers": [{"url": base}],
        "paths": {
            "/list": {"get": {
                "operationId": "qList",
                "parameters": [{"name": "expand", "in": "query", "schema":
                                {"type": "array", "items": {"type": "string"}}}],
                "responses": {"200": {"description": "ok"}}}},
            "/obj": {"get": {
                "operationId": "qObj",
                "parameters": [{"name": "filter", "in": "query",
                                "schema": {"type": "object"}}],
                "responses": {"200": {"description": "ok"}}}},
            "/deep": {"get": {
                "operationId": "qDeep",
                "parameters": [{"name": "where", "in": "query", "style": "deepObject",
                                "schema": {"type": "object"}}],
                "responses": {"200": {"description": "ok"}}}},
            "/scalars": {"get": {
                "operationId": "qScalars",
                "parameters": [
                    {"name": "page", "in": "query", "schema": {"type": "integer"}},
                    {"name": "live", "in": "query", "schema": {"type": "boolean"}},
                    {"name": "q", "in": "query", "schema": {"type": "string"}},
                ],
                "responses": {"200": {"description": "ok"}}}},
        },
    }
    d = tempfile.mkdtemp()
    f = pathlib.Path(d) / "q.json"
    f.write_text(json.dumps(spec))
    out = tempfile.mkdtemp()
    compile_spec(str(f), out)
    return Index(out)


def call(idx, op_id, query):
    SEEN.clear()
    os.environ["SPECPACK_ALLOW_CALLS"] = "1"
    os.environ["SPECPACK_RETRY_ATTEMPTS"] = "0"
    try:
        return perform_call(idx, op_id, query=query)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def sent():
    """The params of the last request line, or {} when nothing arrived.

    Indexing SEEN[-1] directly would turn "no request reached the server" into a
    traceback that hides every check after it — the exact mistake that made a
    probe of mine report "it does not answer" when it had stopped reading.
    """
    if not SEEN:
        return {}
    qs = SEEN[-1].split("?", 1)[1] if "?" in SEEN[-1] else ""
    return parse_qs(qs, keep_blank_values=True)


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    idx = build(base)

    # ------------------------------------------------------------- list value
    res = call(idx, "qList", {"expand": ["customer", "invoice"]})
    q = sent()
    check(q.get("expand") == ["customer", "invoice"],
          "a list arrives as one repeated key with both values", q)
    check("query_encoding" not in res,
          "a list needs no warning: repeated keys ARE the form/explode shape",
          res.get("query_encoding"))

    # ----------------------------------------------------------- object value
    res = call(idx, "qObj", {"filter": {"status": "active", "kind": "x"}})
    q = sent()
    check(q.get("filter[status]") == ["active"] and q.get("filter[kind]") == ["x"],
          "an object arrives as bracketed keys CARRYING ITS VALUES", q)
    check("status" not in q and "kind" not in q,
          "an object does NOT arrive as bare key names (the pre-fix defect)",
          q)
    qe = res.get("query_encoding") or {}
    check("filter" in (qe.get("note") or ""),
          "the response says the object convention was used, and which parameter",
          qe)

    # A nested object keeps its path rather than flattening into a guess.
    res = call(idx, "qDeep", {"where": {"a": {"b": 1}}})
    q = sent()
    check(q.get("where[a][b]") == ["1"],
          "a nested object keeps its full bracket path", q)

    # --------------------------------------------------------------- scalars
    res = call(idx, "qScalars", {"page": 2, "live": True, "q": "two words"})
    q = sent()
    check(q.get("page") == ["2"], "an integer arrives as its digits", q)
    check(q.get("live") == ["true"],
          "a boolean arrives as true/false, not Python's True/False", q)
    check(q.get("q") == ["two words"], "a string with spaces survives encoding", q)
    check("query_encoding" not in res, "plain scalars need no warning",
          res.get("query_encoding"))

    # ------------------------------------------------------- nothing invented
    res = call(idx, "qScalars", {"page": None, "q": "x"})
    q = sent()
    check("page" not in q,
          "a None value is omitted, not sent as the string 'None'", q)
    check(q.get("q") == ["x"], "the other value still goes out", q)

    res = call(idx, "qObj", {"filter": {}})
    q = sent()
    check("filter" not in q and "filter[]" not in str(q),
          "an empty object sends nothing ('' would claim an empty string)", q)

    # ------------------------------------------------------ regression guard
    # The fix must not touch the shape that already worked: a call with no
    # query at all must produce no '?'.
    res = call(idx, "qScalars", {})
    check(SEEN and "?" not in SEEN[-1],
          "no query at all still produces no query string", SEEN[-1] if SEEN else "")

    srv.shutdown()
    total = count
    print(f"\n{total - len(fails)}/{total} checks passed")
    if fails:
        print("FAILED: " + "; ".join(fails))
        return 1
    print("QUERY VALUES REACH THE API WITH THEIR VALUES")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Declared array serialization must reach the API, not just the file.

Why this exists. Cycle 38 fixed object-valued query params and recorded the one
remaining named hole as `spaceDelimited`/`pipeDelimited`. Cycle 40 measured that
hole instead of trusting the note:

    "spaceDelimited"  in the 45-spec corpus : 0
    "pipeDelimited"                         : 0
    OAS2 collectionFormat other than multi  : 0

so the note was right about what was theoretically absent and wrong about what
was broken. The real defect was one line away: a list sent as repeated bare keys
(`expand=a&expand=b`), which is the OpenAPI default and which a Rack-style
parser — Stripe's stack — collapses to the LAST value. Measured before the fix
against a server parsing exactly as Rack does:

    ours        expand=customer&expand=invoice      -> server got 'invoice'
    documented  expand[]=customer&expand[]=invoice  -> ['customer','invoice']

`compile` kept only name/in/required/type, so Stripe's own `style: deepObject`
on 282 array params never reached the encoder. The declared style now travels in
a side file (query_styles.json) beside the index — never inside a record, so
every published token figure is untouched.

Each check below reads the request line the server actually received, and the
positive control comes first: a test for "it is not collapsed" proves nothing
until "it can be sent at all" is shown working.
"""
import json
import os
import pathlib
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote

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


def rack_parse(qs):
    """Rack::Utils.parse_nested_query, the part that matters here.

    `k[]` accumulates into a list; a repeated bare `k` overwrites. That single
    rule is why a two-value list sent as `k=a&k=b` arrives as `b`.
    """
    out = {}
    for chunk in qs.split("&"):
        if not chunk:
            continue
        k, _, v = chunk.partition("=")
        k, v = unquote(k), unquote(v.replace("+", " "))
        if k.endswith("[]"):
            out.setdefault(k[:-2], []).append(v)
        else:
            out[k] = v
    return out


NEW = "http://127.0.0.1:PORT"


def spec(base):
    """One spec exercising every declared encoding, plus the defaults."""
    return {
        "openapi": "3.0.3",
        "info": {"title": "styles", "version": "1"},
        "servers": [{"url": base}],
        "paths": {
            # Stripe's declaration: deepObject on an ARRAY, expand:true.
            "/bracketed": {"get": {
                "operationId": "bracketedList",
                "parameters": [{"name": "expand", "in": "query",
                                "style": "deepObject", "explode": True,
                                "schema": {"type": "array",
                                           "items": {"type": "string"}}}],
                "responses": {"200": {"description": "ok"}}}},
            # form + explode false -> one comma-joined value
            "/csv": {"get": {
                "operationId": "csvList",
                "parameters": [{"name": "ids", "in": "query", "style": "form",
                                "explode": False,
                                "schema": {"type": "array",
                                           "items": {"type": "integer"}}}],
                "responses": {"200": {"description": "ok"}}}},
            # the styles the cycle-38 note said were the remaining hole
            "/space": {"get": {
                "operationId": "spaceList",
                "parameters": [{"name": "tags", "in": "query",
                                "style": "spaceDelimited", "explode": False,
                                "schema": {"type": "array",
                                           "items": {"type": "string"}}}],
                "responses": {"200": {"description": "ok"}}}},
            "/pipe": {"get": {
                "operationId": "pipeList",
                "parameters": [{"name": "tags", "in": "query",
                                "style": "pipeDelimited", "explode": False,
                                "schema": {"type": "array",
                                           "items": {"type": "string"}}}],
                "responses": {"200": {"description": "ok"}}}},
            # undeclared array: must stay exactly as it was before this cycle
            "/plain": {"get": {
                "operationId": "plainList",
                "parameters": [{"name": "labels", "in": "query",
                                "schema": {"type": "array",
                                           "items": {"type": "string"}}}],
                "responses": {"200": {"description": "ok"}}}},
            # a value containing the separator cannot be joined honestly
            "/csvsep": {"get": {
                "operationId": "csvSep",
                "parameters": [{"name": "ids", "in": "query", "style": "form",
                                "explode": False,
                                "schema": {"type": "array",
                                           "items": {"type": "string"}}}],
                "responses": {"200": {"description": "ok"}}}},
        },
    }


SWAGGER_TWO = {
    "swagger": "2.0",
    "info": {"title": "sw", "version": "1"},
    "host": "127.0.0.1:PORT",
    "schemes": ["http"],
    "basePath": "/",
    "paths": {
        "/pipes": {"get": {
            "operationId": "swPipes",
            "parameters": [{"name": "ids", "in": "query", "type": "array",
                            "items": {"type": "string"},
                            "collectionFormat": "pipes"}],
            "responses": {"200": {"description": "ok"}}}},

        "/multi": {"get": {
            "operationId": "swMulti",
            "parameters": [{"name": "ids", "in": "query", "type": "array",
                            "items": {"type": "string"},
                            "collectionFormat": "multi"}],
            "responses": {"200": {"description": "ok"}}}},
    },
}


def call(idx, op_id, query):
    SEEN.clear()
    os.environ["SPECPACK_ALLOW_CALLS"] = "1"
    os.environ["SPECPACK_RETRY_ATTEMPTS"] = "0"
    try:
        return perform_call(idx, op_id, query=query)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def sent():
    if not SEEN:
        return {}
    qs = SEEN[-1].split("?", 1)[1] if "?" in SEEN[-1] else ""
    return parse_qs(qs, keep_blank_values=True)


def sent_raw():
    if not SEEN:
        return ""
    return SEEN[-1].split("?", 1)[1] if "?" in SEEN[-1] else ""


def build(doc, base):
    d = pathlib.Path(tempfile.mkdtemp(prefix="sp_style_"))
    f = d / "s.json"
    f.write_text(json.dumps(doc).replace(NEW, base))
    out = d / "idx"
    compile_spec(str(f), str(out))
    return Index(out), out


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    idx, out = build(spec(base), base)

    # ------------------------------------------------ the side table exists
    # Read defensively: a build that stops writing the hint file must FAIL these
    # checks, not crash the run (a crashed test reports nothing, which is how a
    # real regression passes unnoticed).
    qs_file = out / "query_styles.json"
    styles = {}
    if qs_file.exists():
        try:
            styles = json.loads(qs_file.read_text())
        except (OSError, ValueError):
            styles = {}
    check(isinstance(styles, dict) and bool(styles),
          "compile writes the declared-encoding side table", sorted(styles)[:5] or "no file")
    check(styles.get("bracketedList", {}).get("expand") == "bracket",
          "compile records the declared array encoding", styles.get("bracketedList"))
    check("plainList" not in styles,
          "an undeclared array gets no entry (the default is not written down)",
          styles.get("plainList"))
    check(styles.get("csvList", {}).get("ids") == "csv",
          "form+explode:false is recorded as csv", styles.get("csvList"))
    check(styles.get("spaceList", {}).get("tags") == "ssv",
          "spaceDelimited is recorded as ssv", styles.get("spaceList"))
    check(styles.get("pipeList", {}).get("tags") == "pipes",
          "pipeDelimited is recorded as pipes", styles.get("pipeList"))

    # ------------------------------------------ POSITIVE CONTROL: it can be sent
    res = call(idx, "bracketedList", {"expand": ["customer", "invoice"]})
    q = sent()
    check(res.get("status") == 200, "positive: the call answers 200", str(res)[:200])
    check(q.get("expand[]") == ["customer", "invoice"],
          "declared bracket style: both values go out under expand[]", q)
    check("expand" not in q,
          "declared bracket style: the bare key is NOT used (it is what collapses)", q)
    rack = rack_parse(sent_raw())
    check(rack.get("expand") == ["customer", "invoice"],
          "a Rack-style parser nests both values into a list", rack)
    qe = res.get("query_encoding") or {}
    check("expand" in (qe.get("note") or ""),
          "the response says which encoding was used and why", qe)

    # This is the defect, stated as a fact about the wire: with the bare key it
    # would have been one value. Re-encode by hand to prove the comparison is
    # not vacuous.
    collapsed = rack_parse("expand=customer&expand=invoice")
    check(collapsed.get("expand") == "invoice",
          "control: the same two values as bare keys collapse to the last one",
          collapsed)

    # --------------------------------------------------- joined single-key forms
    res = call(idx, "csvList", {"ids": [1, 2, 3]})
    q = sent()
    check(q.get("ids") == ["1,2,3"],
          "form+explode:false joins with commas into one value", q)
    check("query_encoding" in res, "the joined form is reported to the caller",
          res.get("query_encoding"))

    res = call(idx, "spaceList", {"tags": ["a", "b"]})
    check(sent().get("tags") == ["a b"],
          "spaceDelimited joins with a space (the style the note called a hole)",
          sent())

    res = call(idx, "pipeList", {"tags": ["a", "b"]})
    check(sent().get("tags") == ["a|b"],
          "pipeDelimited joins with a pipe", sent())

    # ----------------------------------------- defaults must not have moved
    res = call(idx, "plainList", {"labels": ["x", "y"]})
    q = sent()
    check(q.get("labels") == ["x", "y"],
          "an undeclared array keeps repeated bare keys, exactly as before", q)
    check("query_encoding" not in res,
          "an undeclared array needs no note: nothing was assumed",
          res.get("query_encoding"))

    # ---------------------------------- a separator inside a value is refused
    res = call(idx, "csvSep", {"ids": ["a,b", "c"]})
    q = sent()
    check(q.get("ids") == ["a,b", "c"],
          "a value containing the separator is sent as repeated keys, not mangled",
          q)
    qe = res.get("query_encoding") or {}
    check("could not be joined" in (qe.get("note") or ""),
          "and the caller is told why the declared form was not used", qe)

    # --------------------------------------- Swagger 2.0 spelling is read too
    sw_out = pathlib.Path(tempfile.mkdtemp(prefix="sp_sw_"))
    sw_f = sw_out / "sw.json"
    sw_f.write_text(json.dumps(SWAGGER_TWO).replace("PORT", str(srv.server_address[1])))
    compile_spec(str(sw_f), str(sw_out / "idx"))
    sw = Index(sw_out / "idx")
    check(sw.query_styles.get("swPipes", {}).get("ids") == "pipes",
          "Swagger 2.0 collectionFormat:pipes is recorded", sw.query_styles)
    check("swMulti" not in sw.query_styles,
          "collectionFormat:multi is the default and is not written down",
          sw.query_styles)
    res = call(sw, "swPipes", {"ids": ["a", "b"]})
    check(sent().get("ids") == ["a|b"],
          "Swagger 2.0 pipes collectionFormat actually joins on the wire", sent())

    # ------------------------------- an old index without the file still works
    if qs_file.exists():
        qs_file.unlink()
    old = Index(out)
    check(getattr(old, "query_styles", None) == {},
          "an index built before this cycle loads with no styles, not an error",
          getattr(old, "query_styles", "missing"))
    res = call(old, "bracketedList", {"expand": ["a", "b"]})
    check(sent().get("expand") == ["a", "b"],
          "and such an index falls back to the old repeated-key shape", sent())

    srv.shutdown()
    total = count
    print(f"\n{total - len(fails)}/{total} checks passed")
    if fails:
        print("FAILED: " + "; ".join(fails))
        return 1
    print("DECLARED ARRAY SERIALIZATION REACHES THE API")
    return 0


if __name__ == "__main__":
    sys.exit(main())

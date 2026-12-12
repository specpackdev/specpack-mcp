#!/usr/bin/env python3
"""The request body must be encoded in the shape the operation declares.

Why this exists: `perform_call` did `json.dumps(body)` for every body and copied
the Content-Type straight out of the spec. So an operation declaring
`application/x-www-form-urlencoded` got a JSON document labelled as a form.
Measured on the wire before the fix, against a local server that records bytes:

    spec declares application/x-www-form-urlencoded
    Content-Type received : application/x-www-form-urlencoded
    raw body received     : b'{"amount": 500, "currency": "usd"}'
    body is valid JSON    : YES        <- and no form parser can read it

That is not a rare shape. Measured over the 52 specs on this box, 1,047 OAS3
operations declare a request body and **616 of them** declare a first media type
that is not JSON: 611 form-urlencoded (Stripe, Adyen — including the very specs
the published benchmark rests on), 2 octet-stream, 2 multipart, 1 text/plain.
A further 241 come from Swagger 2.0 `in: body` + `consumes`, a form `compile`
did not read at all, so those records had no media type and the client fell back
to JSON by default.

Two fixes are pinned here:
  1. `compile` prefers a JSON media type when the spec offers one, and reads the
     Swagger 2.0 body form at all.
  2. `perform_call` encodes to match: JSON stays JSON, form becomes
     urlencoded, text/plain takes a string as-is, and a declaration that cannot
     be produced from a JSON body is reported in `body_encoding` instead of
     being sent under a false Content-Type.

The server records the raw bytes and headers, so every check is a measurement of
what actually went out, not a reading of the code.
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
    def _record(self):
        n = int(self.headers.get("Content-Length") or 0)
        SEEN.append({
            "method": self.command,
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "raw": self.rfile.read(n) if n else b"",
        })
        out = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_POST = do_PUT = do_PATCH = do_GET = _record

    def log_message(self, *a):
        pass


MEDIA_CASES = [
    # (op_id, path, declared media types, body to send)
    ("sendForm", "/form", ["application/x-www-form-urlencoded"],
     {"amount": 500, "currency": "usd", "description": "two words", "metadata": {"order": "42"},
      "capture": True, "refund": False, "note": None}),
    ("sendText", "/text", ["text/plain"], "hello world"),
    ("sendTextObj", "/textobj", ["text/plain"], {"note": "hi"}),
    ("sendJson", "/json", ["application/json"], {"a": 1, "b": [1, 2]}),
    ("sendJsonFirst", "/jsonfirst", ["application/x-www-form-urlencoded", "application/json"],
     {"a": 1}),
    ("sendMulti", "/multi", ["multipart/form-data"], {"a": 1}),
    ("sendBin", "/bin", ["application/octet-stream"], {"a": 1}),
    ("sendWild", "/wild", ["*/*"], {"a": 1}),
]


def build(base):
    paths = {}
    for op_id, path, media, _ in MEDIA_CASES:
        paths[path] = {"post": {
            "operationId": op_id,
            "requestBody": {"required": True,
                            "content": {m: {"schema": {"type": "object"}} for m in media}},
            "responses": {"200": {"description": "ok"}},
        }}
    # Swagger 2.0 siblings: the body is a parameter, the media type is `consumes`.
    sw2 = {
        "swagger": "2.0",
        "info": {"title": "sw2", "version": "1"},
        "host": base.split("//")[1].split("/")[0].split(":")[0],
        "basePath": "/",
        "schemes": ["http"],
        "consumes": ["application/x-www-form-urlencoded"],
        "paths": {
            "/sw2form": {"post": {
                "operationId": "sw2Form",
                "parameters": [{"name": "payload", "in": "body", "required": True,
                                "schema": {"type": "object"}}],
                "responses": {"200": {"description": "ok"}}}},
            "/sw2json": {"post": {
                "operationId": "sw2Json",
                "consumes": ["application/json"],
                "parameters": [{"name": "payload", "in": "body", "required": True,
                                "schema": {"type": "object"}}],
                "responses": {"200": {"description": "ok"}}}},
        },
    }
    port = base.rsplit(":", 1)[-1]
    sw2["host"] = "127.0.0.1:" + port
    d = tempfile.mkdtemp()
    f = pathlib.Path(d) / "media.json"
    f.write_text(json.dumps({
        "openapi": "3.0.3",
        "info": {"title": "media", "version": "1"},
        "servers": [{"url": base}],
        "paths": paths,
    }))
    g = pathlib.Path(d) / "sw2.json"
    g.write_text(json.dumps(sw2))
    out = tempfile.mkdtemp()
    compile_spec(str(f), out)
    out2 = tempfile.mkdtemp()
    compile_spec(str(g), out2)
    return Index(out), Index(out2)


def call(idx, op_id, body):
    SEEN.clear()
    os.environ["SPECPACK_ALLOW_CALLS"] = "1"
    try:
        return perform_call(idx, op_id, body=body)
    except Exception as e:  # noqa: BLE001
        # A raise is itself a finding; report it as an error-shaped result so the
        # rest of the measurements still run.
        return {"error": f"{type(e).__name__}: {e}"}


def seen():
    """The last request the server recorded, or an empty record when none came.

    Indexing SEEN[-1] directly would turn "no request reached the server" into a
    traceback that hides every check after it. That exact mistake made a probe
    of mine in cycle 35 report "search does not answer" when it had simply
    stopped reading.
    """
    if not SEEN:
        return {"method": "", "path": "", "headers": {}, "raw": b""}
    return SEEN[-1]


def by_id(idx, op_id):
    for r in idx.ops:
        if r["id"] == op_id:
            return r
    # Not an exception: a missing record is a FAIL to report, not a reason to
    # stop measuring. (In the negative control the old compile never sees the
    # Swagger 2.0 body at all, and the run must still reach the wire checks.)
    return {"id": op_id, "body": {}, "m": "POST", "p": "/" + op_id}


def ctype_of(idx, op_id):
    return (by_id(idx, op_id).get("body") or {}).get("content_type")


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    idx, sw2 = build(base)
    os.environ["SPECPACK_RETRY_ATTEMPTS"] = "0"

    # ---------------------------------------------------------------- compile
    check(ctype_of(idx, "sendForm") == "application/x-www-form-urlencoded",
          "compile keeps a non-JSON media type as declared",
          by_id(idx, "sendForm")["body"])

    # A spec that lists the form type FIRST must still advertise JSON: the tool
    # can only send JSON or a form, and JSON is the shape that carries structure.
    check(ctype_of(idx, "sendJsonFirst") == "application/json",
          "compile prefers a declared JSON media type over a non-JSON one listed first",
          by_id(idx, "sendJsonFirst")["body"])

    check(ctype_of(idx, "sendText") == "text/plain",
          "compile keeps text/plain when there is no JSON alternative",
          by_id(idx, "sendText")["body"])

    # Swagger 2.0: the body was invisible to compile before this.
    check(ctype_of(sw2, "sw2Form") == "application/x-www-form-urlencoded",
          "compile reads a Swagger 2.0 in:body parameter and its consumes",
          by_id(sw2, "sw2Form").get("body"))
    check(ctype_of(sw2, "sw2Json") == "application/json",
          "compile honours an operation-level consumes override",
          by_id(sw2, "sw2Json").get("body"))

    # ------------------------------------------------------------------ form
    res = call(idx, "sendForm", MEDIA_CASES[0][3])
    w = seen()
    check(w["headers"].get("content-type") == "application/x-www-form-urlencoded",
          "form op: Content-Type on the wire is form-urlencoded",
          w["headers"].get("content-type"))
    check(res.get("status") == 200, "form op: call succeeded", res)
    raw = w["raw"]
    check(not raw.startswith(b"{"),
          "form op: body is NOT a JSON document", raw[:80])
    form = parse_qs(raw.decode(), keep_blank_values=True)
    check(form.get("amount") == ["500"], "form op: number arrives as a value", form.get("amount"))
    check(form.get("currency") == ["usd"], "form op: string arrives as a value", form.get("currency"))
    check(form.get("description") == ["two words"],
          "form op: a value with spaces survives encoding", form.get("description"))
    check(form.get("capture") == ["true"] and form.get("refund") == ["false"],
          "form op: booleans become true/false, not True/False",
          (form.get("capture"), form.get("refund")))
    check("note" not in form, "form op: a None value is omitted, not sent as 'None'", form.get("note"))
    check(form.get("metadata") == ['{"order": "42"}'],
          "form op: a nested object is carried as JSON in its field, never dropped",
          form.get("metadata"))
    check("body_encoding" not in res,
          "form op: no warning, because the body WAS encoded as declared", res.get("body_encoding"))

    # ------------------------------------------------------------------ text
    res = call(idx, "sendText", "hello world")
    w = seen()
    check(w["headers"].get("content-type") == "text/plain",
          "text op: Content-Type is text/plain", w["headers"].get("content-type"))
    check(w["raw"] == b"hello world",
          "text op: a string body is sent as-is, not JSON-quoted", w["raw"])

    res = call(idx, "sendTextObj", {"note": "hi"})
    w = seen()
    check(json.loads(w["raw"]) == {"note": "hi"},
          "text op with an object: JSON is sent (the only shape the tool can express)", w["raw"])
    check(w["headers"].get("content-type") == "text/plain",
          "text op with an object: the declared type is still declared", w["headers"].get("content-type"))

    # ------------------------------------------------------------------ json
    res = call(idx, "sendJson", {"a": 1, "b": [1, 2]})
    w = seen()
    check(w["headers"].get("content-type") == "application/json",
          "json op: unchanged Content-Type", w["headers"].get("content-type"))
    check(json.loads(w["raw"]) == {"a": 1, "b": [1, 2]},
          "json op: unchanged JSON bytes", w["raw"])

    res = call(idx, "sendJsonFirst", {"a": 1})
    w = seen()
    check(w["headers"].get("content-type") == "application/json"
          and json.loads(w["raw"]) == {"a": 1},
          "json-preferred op: JSON goes out as JSON", (w["headers"].get("content-type"), w["raw"]))

    # ------------------------------------------------- not representable
    # Cycle 48 changed what happens here: multipart and octet-stream ARE now
    # encoded (see tests/test_binary_payloads.py). What still must hold is that
    # an UNMARKED body on those operations is reported rather than silently
    # sent under a media type the caller could not have meant.
    for op_id, declared in (("sendMulti", "multipart/form-data"),
                            ("sendBin", "application/octet-stream")):
        res = call(idx, op_id, {"a": 1})
        # Either it was encoded in the declared shape (no warning), or the
        # caller is told — what must never happen is a silent lie about it.
        be = res.get("body_encoding") or {}
        if be:
            check(be.get("declared") == declared,
                  f"{declared}: the warning names the declared type", be)
            check(be.get("sent_as") != declared,
                  f"{declared}: and does not claim it was sent as declared", be)
        else:
            w = seen()
            got = (w["headers"].get("content-type") or "").split(";")[0].strip()
            check(got == declared,
                  f"{declared}: no warning means it really was sent as declared",
                  got)

    res = call(idx, "sendWild", {"a": 1})
    check("body_encoding" not in res,
          "wildcard */*: no warning, JSON is a legitimate answer to a wildcard",
          res.get("body_encoding"))

    # ------------------------------------------------------------- swagger 2
    res = call(sw2, "sw2Form", {"amount": "700", "ok": True})
    w = seen()
    check(w["headers"].get("content-type") == "application/x-www-form-urlencoded",
          "swagger2 form op: Content-Type is form-urlencoded", w["headers"].get("content-type"))
    form = parse_qs(w["raw"].decode(), keep_blank_values=True)
    check(form.get("amount") == ["700"] and form.get("ok") == ["true"],
          "swagger2 form op: the body really is a form", form)

    res = call(sw2, "sw2Json", {"amount": 700})
    w = seen()
    check(w["headers"].get("content-type") == "application/json"
          and json.loads(w["raw"]) == {"amount": 700},
          "swagger2 json op: operation-level consumes wins", (w["headers"].get("content-type"), w["raw"]))

    # ------------------------------------------------------------ no body
    res = call(idx, "sendJson", None)
    w = seen()
    check("content-type" not in w["headers"],
          "no body: no Content-Type is invented", w["headers"].get("content-type"))

    srv.shutdown()
    total = count
    print(f"\n{total - len(fails)}/{total} checks passed")
    if fails:
        print("FAILED: " + "; ".join(fails))
        return 1
    print("BODY ENCODING MATCHES THE DECLARED MEDIA TYPE")
    return 0


if __name__ == "__main__":
    sys.exit(main())

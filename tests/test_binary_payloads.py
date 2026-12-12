#!/usr/bin/env python3
"""Binary payloads must work in BOTH directions.

Why this exists. Cycle 47 fixed operation-level `servers`, which for the first
time routed three published operations to the hosts their specs name:

    GitHub  POST repos/{owner}/{repo}/releases/{id}/assets  -> uploads.github.com
    Stripe  POST /v1/files                                  -> files.stripe.com
    Stripe  GET  /v1/quotes/{quote}/pdf                     -> files.stripe.com

Every one of those three is a *binary* operation, and the call path could not
carry bytes in either direction. Measured before any fix, against a local server
that records the bytes it received (probe48_binary.py):

  request  octet-stream   Content-Type application/json ; body b'"hello world"'
                          -> the file arrived as a quoted JSON string, 2 bytes
                             longer than the file, with a JSON media type
  request  multipart      Content-Type application/json ; body
                          b'{"purpose": "receipt", "file": "BINARY-PAYLOAD"}'
                          -> no boundary, no parts: a multipart parser reads
                             nothing, and the 400 it returns describes a request
                             the caller never made
  response application/pdf  body_preview '%PDF-1.4\\n%????...' with the note
                          "response is not valid JSON" -> a downloaded PDF could
                          not be saved, and could not be told from a corrupt one

Every check below reads bytes the local server actually received, or bytes the
call actually returned. No network: local sockets only.
"""
import base64
import hashlib
import json
import os
import pathlib
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SPECPACK_ALLOW_CALLS"] = "1"

from specpack.compile import compile_spec  # noqa: E402
from specpack.mcp_server import Index, perform_call  # noqa: E402

fails = []
count = 0
SEEN = []

PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 2
TXT = "plain text answer, not JSON at all".encode()


def check(ok, label, detail=""):
    global count
    count += 1
    if ok:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}  {detail}")
        fails.append(label)


class H(BaseHTTPRequestHandler):
    def _serve(self, body, ct):
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/pdf"):
            self._serve(PDF, "application/pdf")
        elif self.path.startswith("/png"):
            self._serve(PNG, "image/png")
        elif self.path.startswith("/unlabelled"):
            # A server that mislabels binary bytes as text — measured on real
            # APIs often enough. Without a byte sniff this arrives as mojibake.
            self._serve(PNG, "text/plain")
        elif self.path.startswith("/text"):
            self._serve(TXT, "text/plain")
        else:
            self._serve(json.dumps({"ok": True}).encode(), "application/json")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        SEEN.append({"path": self.path,
                     "content_type": self.headers.get("Content-Type") or "",
                     "bytes": len(raw), "raw": raw})
        self._serve(json.dumps({"ok": True}).encode(), "application/json")

    def log_message(self, *a):
        pass


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    doc = {
        "openapi": "3.0.3",
        "info": {"title": "binary", "version": "1"},
        "servers": [{"url": base}],
        "paths": {
            "/pdf": {"get": {"operationId": "getPdf", "responses": {"200": {
                "description": "pdf", "content": {"application/pdf": {
                    "schema": {"type": "string", "format": "binary"}}}}}}},
            "/png": {"get": {"operationId": "getPng", "responses": {"200": {
                "description": "png", "content": {"image/png": {
                    "schema": {"type": "string", "format": "binary"}}}}}}},
            "/unlabelled": {"get": {"operationId": "getUnlabelled", "responses": {
                "200": {"description": "png, mislabelled"}}}},
            "/text": {"get": {"operationId": "getText", "responses": {
                "200": {"description": "text"}}}},
            "/as-json": {"get": {"operationId": "getJson", "responses": {
                "200": {"description": "json"}}}},
            "/upload-octet": {"post": {"operationId": "uploadOctet",
                "requestBody": {"content": {"application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}}}},
                "responses": {"200": {"description": "ok"}}}},
            "/upload-multipart": {"post": {"operationId": "uploadMultipart",
                "requestBody": {"content": {"multipart/form-data": {"schema": {
                    "type": "object", "properties": {
                        "purpose": {"type": "string"},
                        "expand": {"type": "array", "items": {"type": "string"}},
                        "file": {"type": "string", "format": "binary"}},
                    "required": ["file"]}}}},
                "responses": {"200": {"description": "ok"}}}},
            "/upload-form": {"post": {"operationId": "uploadForm",
                "requestBody": {"content": {
                    "application/x-www-form-urlencoded": {"schema": {
                        "type": "object", "properties": {"a": {"type": "string"}}}}}},
                "responses": {"200": {"description": "ok"}}}},
        },
    }
    d = pathlib.Path(tempfile.mkdtemp(prefix="sp48t_"))
    f = d / "s.json"
    f.write_text(json.dumps(doc))
    out = d / "idx"
    compile_spec(str(f), str(out))
    idx = Index(str(out))

    # ------------------------------------------------------------------ responses
    print("== a downloaded binary must come back as bytes, not mojibake")
    r = perform_call(idx, "getPdf")
    check(r.get("status") == 200, "the call itself succeeded", str(r)[:200])
    b = r.get("binary") or {}
    check(bool(b), "the response is reported as binary", str(sorted(r))[:200])
    check(b.get("content_type", "").startswith("application/pdf"),
          "the response media type is named", str(b.get("content_type")))
    check(b.get("bytes") == len(PDF), "the byte count is the payload's",
          f"{b.get('bytes')} vs {len(PDF)}")
    check(b.get("sha256") == hashlib.sha256(PDF).hexdigest(),
          "the sha256 is of the payload", str(b.get("sha256"))[:20])
    got = base64.b64decode(b.get("base64") or "")
    check(got == PDF, "the base64 decodes back to the exact bytes",
          f"{len(got)} bytes")
    check("body_preview" not in r or not r.get("body_preview"),
          "no mojibake preview is offered instead", str(r.get("body_preview"))[:60])
    note = str(r.get("note") or "")
    check("not valid JSON" not in note,
          "a PDF is not reported as a malformed response", note[:80])

    r = perform_call(idx, "getPng")
    b = r.get("binary") or {}
    check(base64.b64decode(b.get("base64") or "") == PNG,
          "a PNG round-trips byte-exactly", f"{b.get('bytes')} bytes")

    r = perform_call(idx, "getUnlabelled")
    b = r.get("binary") or {}
    check(b.get("bytes") == len(PNG),
          "binary bytes are detected even when the server labels them text/plain",
          f"{b.get('bytes')} vs {len(PNG)}")

    print("== a text answer must still be text (the fix must not eat it)")
    r = perform_call(idx, "getText")
    check("binary" not in r, "text/plain is not treated as binary", str(sorted(r))[:150])
    check(TXT.decode() in (r.get("body_preview") or ""),
          "its content is still readable", str(r.get("body_preview"))[:60])

    r = perform_call(idx, "getJson")
    check(r.get("body") == {"ok": True}, "JSON is still parsed as JSON",
          str(r.get("body"))[:80])
    check("binary" not in r, "and is not treated as binary")

    # ------------------------------------------------------------------ requests
    print("== an octet-stream upload must send the file's bytes")
    payload = b"\x00\x01binary-file\xff\xfe"
    del SEEN[:]
    r = perform_call(idx, "uploadOctet",
                     body={"$base64": base64.b64encode(payload).decode(),
                           "filename": "asset.bin"})
    check(r.get("status") == 200, "the call succeeded", str(r)[:200])
    s = SEEN[-1]
    check(s["content_type"].split(";")[0].strip() == "application/octet-stream",
          "Content-Type is the declared octet-stream", s["content_type"])
    check(s["raw"] == payload, "the server received the exact bytes, unquoted",
          repr(s["raw"])[:80])
    check(s["bytes"] == len(payload), "and no JSON quoting was added",
          f"{s['bytes']} vs {len(payload)}")
    check(r.get("body_encoding") is None,
          "no 'sent as JSON' warning is raised", str(r.get("body_encoding"))[:120])

    print("== a bare string body on an octet-stream op is the file, not a JSON string")
    del SEEN[:]
    perform_call(idx, "uploadOctet", body="raw text payload")
    s = SEEN[-1]
    check(s["raw"] == b"raw text payload",
          "the string's own bytes are sent, unquoted", repr(s["raw"])[:60])
    check(s["content_type"].split(";")[0].strip() == "application/octet-stream",
          "under the declared media type", s["content_type"])

    print("== a multipart upload must be a real multipart body")
    del SEEN[:]
    filebytes = b"\x89PNG\r\n\x1a\nFILE"
    r = perform_call(idx, "uploadMultipart", body={
        "purpose": "receipt",
        "expand": ["a", "b"],
        "file": {"$base64": base64.b64encode(filebytes).decode(),
                 "filename": "receipt.png"},
    })
    check(r.get("status") == 200, "the call succeeded", str(r)[:200])
    s = SEEN[-1]
    ct = s["content_type"]
    check(ct.startswith("multipart/form-data"), "Content-Type is multipart/form-data",
          ct)
    boundary = ""
    if "boundary=" in ct:
        boundary = ct.split("boundary=")[1].split(";")[0].strip().strip('"')
    check(bool(boundary), "a boundary is declared in the header", ct)
    raw = s["raw"]
    check(raw.startswith(f"--{boundary}".encode()),
          "the body starts with that boundary", repr(raw[:40]))
    check(raw.rstrip().endswith(f"--{boundary}--".encode()),
          "and ends with the closing boundary", repr(raw[-40:]))
    check(b'name="purpose"' in raw and b"receipt" in raw,
          "a scalar field is a text part with its value")
    check(b'name="file"; filename="receipt.png"' in raw,
          "the marked field is a file part with its filename",
          repr(raw[:400]))
    check(b"Content-Type: image/png" in raw,
          "and carries a media type guessed from the filename",
          repr(raw[:400]))
    check(b"\x89PNG\r\n\x1a\nFILE" in raw,
          "the file's exact bytes are in the body, not base64")
    check(b'name="expand"' in raw and raw.count(b'name="expand"') == 2,
          "an array repeats its field name (what a form parser reads as a list)",
          str(raw.count(b'name="expand"')))
    check(r.get("body_encoding") is None,
          "no 'sent as JSON' warning is raised", str(r.get("body_encoding"))[:120])

    print("== a form body must NOT be turned into multipart (the fix must not spread)")
    del SEEN[:]
    perform_call(idx, "uploadForm", body={"a": "1"})
    s = SEEN[-1]
    check(s["content_type"].split(";")[0].strip() == "application/x-www-form-urlencoded",
          "form-urlencoded is still form-urlencoded", s["content_type"])
    check(s["raw"] == b"a=1", "and its body is unchanged", repr(s["raw"]))

    print("== a body that cannot be expressed is still reported, not silently sent")
    del SEEN[:]
    r = perform_call(idx, "uploadOctet", body={"not": "marked"})
    s = SEEN[-1]
    check(bool(r.get("body_encoding")),
          "an unmarked JSON object on a binary op warns instead of guessing",
          str(r.get("body_encoding"))[:120])
    check(b"$base64" in (str(r.get("body_encoding")).encode()),
          "and the warning names the marker to use",
          str(r.get("body_encoding"))[:160])

    print("== the marker is explicit: an ordinary base64-looking string is not decoded")
    del SEEN[:]
    perform_call(idx, "uploadOctet", body="aGVsbG8=")
    s = SEEN[-1]
    check(s["raw"] == b"aGVsbG8=",
          "a plain string is sent verbatim, never auto-decoded", repr(s["raw"]))

    print("== describe says which operations carry bytes, and nothing else pays")
    d = idx.describe("uploadMultipart")
    check(d.get("binary") == "in",
          "describe marks an upload as binary-in", str(d.get("binary")))
    d = idx.describe("getPdf")
    check(d.get("binary") == "out",
          "describe marks a download as binary-out", str(d.get("binary")))
    d = idx.describe("getJson")
    check("binary" not in d,
          "an ordinary JSON operation pays nothing for this", str(sorted(d))[:150])

    print("== the hint is paid only by the caller who needs it")
    del SEEN[:]
    r = perform_call(idx, "uploadMultipart", body={"purpose": "receipt"})
    check(bool(r.get("binary_body_expected")),
          "an upload call is told how to mark a file",
          str(r.get("binary_body_expected"))[:120])
    check("$base64" in str(r.get("binary_body_expected")),
          "and the hint names the marker")
    check(bool(r.get("binary_response_expected")) is False,
          "an upload-only operation is not told about a file coming back",
          str(r.get("binary_response_expected"))[:80])

    r = perform_call(idx, "uploadForm", body={"a": "1"})
    check("binary_body_expected" not in r and "binary_response_expected" not in r,
          "a non-binary operation gets no binary hints",
          str(sorted(r))[:150])

    # ---------------------------------------------------------------- index side
    print("== the side table is a real file, and it is not one for plain specs")
    import os.path as _op
    check(_op.exists(_op.join(str(out), "binary_ops.json")),
          "binary_ops.json was written for a spec with binary operations")
    plain = pathlib.Path(tempfile.mkdtemp(prefix="sp48p_"))
    (plain / "s.json").write_text(json.dumps({
        "openapi": "3.0.3", "info": {"title": "plain", "version": "1"},
        "servers": [{"url": base}],
        "paths": {"/x": {"get": {"operationId": "getX", "responses": {
            "200": {"description": "ok", "content": {"application/json": {
                "schema": {"type": "object"}}}}}}}},
    }))
    compile_spec(str(plain / "s.json"), str(plain / "idx"))
    check(not _op.exists(_op.join(str(plain / "idx"), "binary_ops.json")),
          "a spec with no binary operation writes no table at all")

    srv.shutdown()

    print()
    if fails:
        print(f"BINARY PAYLOAD CONTRACT: {count - len(fails)}/{count} PASS, "
              f"{len(fails)} FAIL")
        for x in fails:
            print("   FAILED:", x)
        return 1
    print(f"BINARY PAYLOAD CONTRACT VERIFIED: {count}/{count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""A binary answer larger than the inline cap must still be obtainable.

Cycle 48 made binary payloads work up to 64 KB inline and then had to write,
in its own note, that above that the caller got only a size and a hash: "the
same call with a smaller object or a narrower range will fit". That advice is
false for the two operations it was written for — `GET /v1/quotes/{q}/pdf` and
an octet-stream download. The payload IS the file; there is no smaller object.

Measured in cycle 49 against a local server, before any fix (probe49_bigbin.py):

    100 KB PDF   binary.base64 absent, binary.path absent
                 note: "…over the 65,536-byte inline cap… a narrower range will fit"
                 -> NOT SAVEABLE
    300 KB PDF   NO `binary` key at all; the `over` cap returned first and
                 advised a page-size filter on an operation that declares none
                 -> NOT SAVEABLE, and the file was not even recognised as a file

The fix streams a too-large binary body to disk while it arrives, so the bytes
exist as a file the caller can open, and hashes what it wrote. Every check
below reads the file off disk and compares it to the bytes the server sent.
"""
import base64
import hashlib
import json
import os
import pathlib
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SPECPACK_ALLOW_CALLS"] = "1"

from specpack.compile import compile_spec  # noqa: E402
from specpack.mcp_server import B64_MAX, Index, perform_call  # noqa: E402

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


def blob_of(n, marker):
    """n bytes that are unmistakably binary (NUL present) and unique per marker."""
    head = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n" + marker
    body = bytes(range(256)) * ((n // 256) + 2)
    return (head + body)[:n]


BIG = blob_of(B64_MAX + 33_464, b"big")        # ~100 KB: over inline, under MAX_BODY
HUGE = blob_of(300_000, b"huge")               # over both caps
SMALL = blob_of(2_000, b"small")               # under inline: must stay base64
TEXTLIKE = b"plain text answer, " * 20_000     # ~360 KB of text: must NOT be saved

PDF_CT = "application/pdf"


class H(BaseHTTPRequestHandler):
    def _send(self, body, ct):
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/big":
            self._send(BIG, PDF_CT)
        elif p == "/huge":
            self._send(HUGE, PDF_CT)
        elif p == "/small":
            self._send(SMALL, PDF_CT)
        elif p == "/big-text":
            # A text answer over the read cap: the JSON paging path must own it,
            # not the new binary path. Says the fix did not spread.
            self._send(TEXTLIKE, "text/plain")
        elif p == "/big-mislabelled":
            # Binary bytes the server calls text, over the inline cap.
            self._send(BIG, "text/plain")
        else:
            self._send(json.dumps({"ok": True}).encode(), "application/json")

    def log_message(self, *a):
        pass


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def op(name, path, ct="application/pdf"):
        return path, {"get": {"operationId": name, "responses": {"200": {
            "description": "answer", "content": {ct: {
                "schema": {"type": "string", "format": "binary"}}}}}}}

    doc = {
        "openapi": "3.0.3",
        "info": {"title": "bigbin", "version": "1"},
        "servers": [{"url": base}],
        "paths": dict([
            op("getBig", "/big"),
            op("getHuge", "/huge"),
            op("getSmall", "/small"),
            op("getBigText", "/big-text", "text/plain"),
            op("getBigMislabelled", "/big-mislabelled", "text/plain"),
        ]),
    }

    d = pathlib.Path(tempfile.mkdtemp(prefix="sp49t_"))
    save = d / "downloads"
    os.environ["SPECPACK_SAVE_DIR"] = str(save)
    spec = d / "s.json"
    spec.write_text(json.dumps(doc))
    out = d / "idx"
    compile_spec(str(spec), str(out))
    idx = Index(str(out))

    print("== a file over the inline cap must exist on disk, byte-exact")
    for name, blob, label in (("getBig", BIG, "100 KB"), ("getHuge", HUGE, "300 KB")):
        r = perform_call(idx, name)
        b = r.get("binary") or {}
        check(r.get("status") == 200, f"{label}: the call itself succeeded", str(r)[:160])
        check(bool(b), f"{label}: the answer is reported as binary", str(sorted(r))[:160])
        check(not r.get("truncated"),
              f"{label}: it is not reported as a truncated body", str(r.get("truncated")))
        check("hint" not in r or "page-size" not in str(r.get("hint")),
              f"{label}: no page-size advice is given for a file",
              str(r.get("hint"))[:120])
        check(b.get("bytes") == len(blob),
              f"{label}: the byte count is the payload's",
              f"{b.get('bytes')} vs {len(blob)}")
        check(b.get("sha256") == hashlib.sha256(blob).hexdigest(),
              f"{label}: sha256 is of the payload", str(b.get("sha256"))[:20])
        path = b.get("path") or ""
        check(bool(path) and os.path.isfile(path),
              f"{label}: binary.path names a file that exists", path)
        if path and os.path.isfile(path):
            on_disk = pathlib.Path(path).read_bytes()
            check(on_disk == blob,
                  f"{label}: the file on disk is byte-identical to what the server sent",
                  f"{len(on_disk)} bytes vs {len(blob)}")
            check(b.get("saved") is True, f"{label}: the answer says it was saved")
        check("base64" not in b,
              f"{label}: the payload is NOT also inlined as base64 (no 33% blowup)",
              str(list(b))[:100])

    print("== a small binary answer is unchanged: still inline base64")
    r = perform_call(idx, "getSmall")
    b = r.get("binary") or {}
    check(base64.b64decode(b.get("base64") or "") == SMALL,
          "2 KB PDF still round-trips through base64", f"{b.get('bytes')} bytes")
    check("path" not in b, "and no file is written for it")

    print("== the new path must not spread to text")
    r = perform_call(idx, "getBigText")
    check("binary" not in r,
          "a 360 KB text/plain answer is not treated as a file", str(sorted(r))[:160])
    check(not (r.get("binary") or {}).get("path"),
          "and nothing is written to disk for it")

    print("== a mislabelled binary over the cap is still saved")
    r = perform_call(idx, "getBigMislabelled")
    b = r.get("binary") or {}
    check(b.get("bytes") == len(BIG),
          "binary bytes labelled text/plain are recognised by the byte sniff",
          str(b.get("bytes")))
    if b.get("path") and os.path.isfile(b["path"]):
        check(pathlib.Path(b["path"]).read_bytes() == BIG,
              "and the saved file matches byte-for-byte")

    print("== the save location is the caller's, not a hardcoded path")
    check(all(str(save) in (r.get("binary", {}).get("path") or "")
              for r in [perform_call(idx, "getBig")]),
          "files land under SPECPACK_SAVE_DIR", str(save))

    print("== an unwritable save dir must not lose the answer")
    os.environ["SPECPACK_SAVE_DIR"] = str(d / "nope")
    (d / "nope").write_text("not a directory")
    r = perform_call(idx, "getBig")
    b = r.get("binary") or {}
    check(bool(b), "the answer is still reported as binary", str(sorted(r))[:160])
    check(b.get("saved") is not True, "it is not claimed as saved")
    check(bool(b.get("note")), "a note explains why it could not be written",
          str(b.get("note"))[:120])
    check(b.get("bytes") == len(BIG),
          "and the byte count is still the payload's", str(b.get("bytes")))
    os.environ["SPECPACK_SAVE_DIR"] = str(save)

    print("== the operation id cannot escape the save directory")
    evil = {
        "openapi": "3.0.3",
        "info": {"title": "evil", "version": "1"},
        "servers": [{"url": base}],
        "paths": {"/big": {"get": {"operationId": "../../../../tmp/pwned",
                                   "responses": {"200": {"description": "pdf",
                                                 "content": {PDF_CT: {"schema": {
                                                     "type": "string",
                                                     "format": "binary"}}}}}}}},
    }
    spec2 = d / "evil.json"
    spec2.write_text(json.dumps(evil))
    out2 = d / "idx2"
    compile_spec(str(spec2), str(out2))
    idx2 = Index(str(out2))
    real_id = list(idx2.by_id)[0]
    r = perform_call(idx2, real_id)
    path = (r.get("binary") or {}).get("path") or ""
    check(bool(path), "the call returned a saved file", str(sorted(r))[:120])
    check(os.path.dirname(os.path.abspath(path)) == os.path.abspath(str(save)),
          "the file was written inside SPECPACK_SAVE_DIR, not at a traversed path",
          path)
    check(not os.path.exists("/tmp/pwned"), "no file was created outside it")

    shutil.rmtree(d, ignore_errors=True)

    print()
    if fails:
        print(f"BINARY INLINE CAP IS NOT CLOSED: {count - len(fails)}/{count}")
        print("  failed: " + "; ".join(fails))
        return 1
    print(f"LARGE BINARY DOWNLOAD VERIFIED: {count}/{count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

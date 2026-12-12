#!/usr/bin/env python3
"""Cycle 54 gate: recompiling into the same index directory must leave nothing
of the previous document behind, and a failed rebuild must not destroy a
working index.

Measured before this existed (probe54_stale_index.py), on one directory:

    A. compile Alpha  (declares `expand` array-style + a binary upload)
         -> query_styles.json {"listInvoices": {"expand": "csv"}}
         -> binary_ops.json   {"uploadFile": "in"}
    B. compile Beta into the SAME directory   rc=0
         -> both tables still present, keyed by ids Beta uses too
         -> the served index encoded Beta's `expand` as `csv` (Alpha's rule)
            and warned Beta's JSON operation about a binary payload it lacks
    C. FAILED recompile (0 operations)         rc=1
         -> operations.jsonl 488 B -> 0 B while manifest still said 2 ops

Every check below reads a file on disk, the bytes the local server received, or
the JSON an MCP client got back. No check asserts on source text.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
FAILS = []
RECEIVED = []


def check(name, cond, detail=""):
    if cond:
        print(f"PASS  {name}")
    else:
        FAILS.append(name)
        print(f"FAIL  {name}" + (f"  [{detail}]" if detail else ""))


class Rec(BaseHTTPRequestHandler):
    def _ok(self):
        RECEIVED.append({"method": self.command, "path": self.path,
                         "headers": {k.lower(): v for k, v in self.headers.items()},
                         "content_type": self.headers.get("Content-Type", "")})
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _ok
    do_POST = _ok

    def log_message(self, *a):
        pass


def start_server():
    srv = HTTPServer(("127.0.0.1", 0), Rec)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def spec_a(port):
    """Alpha: a declared array serialization AND a binary upload."""
    return {
        "openapi": "3.0.3",
        "info": {"title": "Alpha API", "version": "1.0.0"},
        "servers": [{"url": f"http://127.0.0.1:{port}"}],
        "paths": {
            "/invoices": {"get": {
                "operationId": "listInvoices",
                "summary": "List invoices",
                "parameters": [{
                    "name": "expand", "in": "query", "required": False,
                    "style": "form", "explode": False,
                    "schema": {"type": "array", "items": {"type": "string"}},
                }],
                "responses": {"200": {"description": "ok"}},
            }},
            "/files": {"post": {
                "operationId": "uploadFile",
                "summary": "Upload a file",
                "requestBody": {"content": {"application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}}}},
                "responses": {"201": {"description": "created"}},
            }},
        },
    }


def spec_b(port):
    """Beta: the same path and the same operationId, declaring NEITHER style
    nor binary. If Alpha's tables survive, this document is served with
    Alpha's rules."""
    return {
        "openapi": "3.0.3",
        "info": {"title": "Beta API", "version": "2.0.0"},
        "servers": [{"url": f"http://127.0.0.1:{port}"}],
        "paths": {
            "/invoices": {"get": {
                "operationId": "listInvoices",
                "summary": "List invoices",
                "parameters": [{
                    "name": "expand", "in": "query", "required": False,
                    "schema": {"type": "array", "items": {"type": "string"}},
                }],
                "responses": {"200": {"description": "ok"}},
            }},
            "/notes": {"post": {
                "operationId": "uploadFile",
                "summary": "Create a note",
                "requestBody": {"content": {"application/json": {
                    "schema": {"type": "object",
                               "properties": {"t": {"type": "string"}}}}}},
                "responses": {"201": {"description": "created"}},
            }},
        },
    }


DRIVER = '''
import json, subprocess, sys
idx = sys.argv[1]
ops = sys.argv[2:]
p = subprocess.Popen([sys.executable, "-m", "specpack", "serve", idx],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE, text=True)
def send(o):
    p.stdin.write(json.dumps(o) + "\\n"); p.stdin.flush()
def read():
    line = p.stdout.readline()
    return json.loads(line) if line.strip() else None
send({"jsonrpc":"2.0","id":1,"method":"initialize","params":{
    "protocolVersion":"2024-11-05","capabilities":{},
    "clientInfo":{"name":"t54","version":"0"}}})
read()
send({"jsonrpc":"2.0","method":"notifications/initialized"})
out = {}
for op in ops:
    if op.startswith("describe:"):
        send({"jsonrpc":"2.0","id":7,"method":"tools/call","params":{
            "name":"specpack_describe","arguments":{"id":op.split(":",1)[1]}}})
        rid = 7
    else:
        # "call:<id>:<json args>" — args are needed to observe query encoding
        parts = op.split(":", 2)
        args = {"id": parts[1]}
        if len(parts) > 2:
            args.update(json.loads(parts[2]))
        send({"jsonrpc":"2.0","id":9,"method":"tools/call","params":{
            "name":"specpack_call","arguments":args}})
        rid = 9
    r = read()
    while r and r.get("id") != rid:
        r = read()
    out[op] = json.loads(r["result"]["content"][0]["text"])
print(json.dumps(out))
p.terminate()
p.wait()
'''


def run_session(tmp, idx, ops, env_extra=None):
    drv = os.path.join(tmp, "drive.py")
    if not os.path.isfile(drv):
        with open(drv, "w") as f:
            f.write(DRIVER)
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("SPECPACK_"):
            env.pop(k)
    env["SPECPACK_ALLOW_CALLS"] = "1"
    env.update(env_extra or {})
    r = subprocess.run([PY, drv, idx] + ops, capture_output=True, text=True,
                       env=env, timeout=180)
    if r.returncode != 0:
        raise RuntimeError(f"driver failed: {r.stderr[-800:]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


def compile_spec(path, out, cwd):
    env = dict(os.environ)
    env["PYTHONPATH"] = HERE
    return subprocess.run([PY, "-m", "specpack", "compile", path, "-o", out],
                          capture_output=True, text=True, cwd=cwd, env=env, timeout=120)


def manifest_of(out):
    with open(os.path.join(out, "manifest.json"), encoding="utf-8") as f:
        return json.load(f)


def main():
    srv, port = start_server()
    tmp = tempfile.mkdtemp(prefix="t54_")
    try:
        a = os.path.join(tmp, "alpha.json")
        b = os.path.join(tmp, "beta.json")
        json.dump(spec_a(port), open(a, "w"))
        json.dump(spec_b(port), open(b, "w"))
        out = os.path.join(tmp, "idx")

        # ---- 1. a first build still produces its side tables ---------------
        c = compile_spec(a, out, tmp)
        check("Alpha compiles", c.returncode == 0, (c.stdout + c.stderr)[-300:])
        check("a build that needs query_styles.json writes it",
              os.path.isfile(os.path.join(out, "query_styles.json")))
        check("a build that needs binary_ops.json writes it",
              os.path.isfile(os.path.join(out, "binary_ops.json")))

        # ---- 2. recompiling ANOTHER spec must not inherit them -------------
        c = compile_spec(b, out, tmp)
        check("Beta recompiles into the same directory", c.returncode == 0,
              (c.stdout + c.stderr)[-300:])
        check("the previous document's query_styles.json is GONE",
              not os.path.isfile(os.path.join(out, "query_styles.json")),
              str(sorted(os.listdir(out))))
        check("the previous document's binary_ops.json is GONE",
              not os.path.isfile(os.path.join(out, "binary_ops.json")),
              str(sorted(os.listdir(out))))
        m = manifest_of(out)
        check("the manifest names the document that is installed",
              m.get("title") == "Beta API" and m.get("operation_count") == 2,
              json.dumps(m)[:200])
        check("no build scaffolding is left behind",
              not [n for n in os.listdir(out) if n.startswith(".specpack-build-")],
              str(sorted(os.listdir(out))))

        # ---- 3. the served index no longer applies Alpha's rules -----------
        ARGS = json.dumps({"query": {"expand": ["a", "b"]}})
        RECEIVED.clear()
        r = run_session(tmp, out, [f"call:listInvoices:{ARGS}",
                                   f"call:uploadFile:{json.dumps({'body': {'t': 'hi'}})}"],
                        {"SPECPACK_TOKEN": "tok"})
        check("Beta's array operation is callable",
              r[f"call:listInvoices:{ARGS}"].get("status") == 200,
              json.dumps(r[f"call:listInvoices:{ARGS}"])[:300])
        got = RECEIVED[0]["path"] if RECEIVED else ""
        # With Alpha's leftover rule the array went as `expand=a,b` (csv).
        check("the array is sent with the DEFAULT encoding, not the old document's",
              "expand=a&expand=b" in got, got)
        check("Beta's JSON operation is not warned about a binary payload",
              "binary" not in json.dumps(r[f"call:uploadFile:{json.dumps({'body': {'t': 'hi'}})}"]).lower(),
              json.dumps(r[f"call:uploadFile:{json.dumps({'body': {'t': 'hi'}})}"])[:400])

        # ---- 4. back the other way: hints reappear when the spec needs them -
        c = compile_spec(a, out, tmp)
        check("Alpha recompiles back into the same directory", c.returncode == 0,
              (c.stdout + c.stderr)[-300:])
        check("its query_styles.json is written again",
              os.path.isfile(os.path.join(out, "query_styles.json")))
        check("its binary_ops.json is written again",
              os.path.isfile(os.path.join(out, "binary_ops.json")))
        RECEIVED.clear()
        r = run_session(tmp, out, [f"call:listInvoices:{ARGS}"], {"SPECPACK_TOKEN": "tok"})
        got = RECEIVED[0]["path"] if RECEIVED else ""
        check("Alpha's declared csv encoding is applied after the round trip",
              "expand=a%2Cb" in got or "expand=a,b" in got, got)

        # ---- 5. a FAILED rebuild must not destroy a working index ----------
        ok_ops = open(os.path.join(out, "operations.jsonl"), "rb").read()
        ok_manifest = open(os.path.join(out, "manifest.json"), "rb").read()
        broken = os.path.join(tmp, "broken.json")
        json.dump({"openapi": "3.0.3", "info": {"title": "Broken", "version": "0"},
                   "webhooks": {"ping": {"post": {"responses": {}}}}},
                  open(broken, "w"))
        c = compile_spec(broken, out, tmp)
        check("a spec with no operations still fails loudly", c.returncode == 1,
              (c.stdout + c.stderr)[-200:])
        check("the working operations.jsonl is untouched by the failure",
              open(os.path.join(out, "operations.jsonl"), "rb").read() == ok_ops,
              f"{len(ok_ops)} -> {os.path.getsize(os.path.join(out, 'operations.jsonl'))} bytes")
        check("the working manifest is untouched by the failure",
              open(os.path.join(out, "manifest.json"), "rb").read() == ok_manifest)
        check("the failed build left no scaffolding",
              not [n for n in os.listdir(out) if n.startswith(".specpack-build-")],
              str(sorted(os.listdir(out))))
        r = run_session(tmp, out, [f"call:listInvoices:{ARGS}"], {"SPECPACK_TOKEN": "tok"})
        check("the server still serves the previous index after a failed rebuild",
              r[f"call:listInvoices:{ARGS}"].get("status") == 200,
              json.dumps(r[f"call:listInvoices:{ARGS}"])[:300])

        # ---- 6. a build into a brand-new directory has no side tables ------
        fresh = os.path.join(tmp, "fresh")
        c = compile_spec(os.path.join(HERE, "examples", "widgets.json"), fresh, tmp)
        check("the shipped example compiles into an empty directory",
              c.returncode == 0, (c.stdout + c.stderr)[-300:])
        check("an index that needs no hints has no hint files",
              not os.path.isfile(os.path.join(fresh, "query_styles.json"))
              and not os.path.isfile(os.path.join(fresh, "binary_ops.json")),
              str(sorted(os.listdir(fresh))))
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if FAILS:
        print(f"{len(FAILS)} FAILED: " + "; ".join(FAILS))
        return 1
    print("test_stale_index: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

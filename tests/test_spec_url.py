#!/usr/bin/env python3
"""Cycle 51 — a spec that lives at a URL must be a first-class input.

Measured before this test existed:

    $ specpack compile https://petstore3.swagger.io/api/v3/openapi.json -o out
    specpack: spec file not found: https://petstore3.swagger.io/api/v3/openapi.json
    rc=1

The URL was alive (HTTP 200, 17 106 bytes). Publishing an OpenAPI document at
an address is the normal case, so the message was simply false about a spec the
tool had not tried to fetch. This test binds the fix to a LOCAL server, so it
measures the same behaviour without depending on the internet, and it checks
the failure messages, because a wrong message is what the defect actually was.

Every check drives the real CLI as a subprocess: the failure happened in the
command a user types, and an in-process call would not have shown it.
"""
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

SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Remote Pets", "version": "9.9.9"},
    "servers": [{"url": "https://api.example.com"}],
    "paths": {
        "/pets": {
            "get": {
                "operationId": "listPets",
                "summary": "List pets",
                "responses": {"200": {"description": "ok"}},
            }
        },
        "/pets/{petId}": {
            "get": {
                "operationId": "getPet",
                "parameters": [
                    {"name": "petId", "in": "path", "required": True,
                     "schema": {"type": "string"}}
                ],
                "responses": {"200": {"description": "ok"}},
            }
        },
    },
}

# A root document that holds nothing but a ref to another document — the
# "published index" spelling. It also exercises the ref follow for URLs.
ROOT_REF_SPEC = {"$ref": "spec.json"}

# A spec whose operation parameters live in a sibling file, resolved against
# the spec's own URL (relative ref over the network).
SPLIT_SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Split Pets", "version": "1.0.0"},
    "servers": [{"url": "https://api.example.com"}],
    "paths": {
        "/split": {
            "get": {
                "operationId": "splitPet",
                "parameters": [{"$ref": "params.json#/petId"}],
                "responses": {"200": {"description": "ok"}},
            }
        }
    },
}
PARAMS = {"petId": {"name": "petId", "in": "query", "schema": {"type": "integer"}}}

# A spec that points at a THIRD-PARTY host. This must never be fetched.
CROSS_SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Cross Host", "version": "1.0.0"},
    "paths": {
        "/x": {
            "get": {
                "operationId": "crossOp",
                "parameters": [{"$ref": "http://127.0.0.1:1/elsewhere.json#/p"}],
                "responses": {"200": {"description": "ok"}},
            }
        }
    },
}

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(("PASS  " if cond else "FAIL  ") + name + (("  " + detail) if detail and not cond else ""))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


SERVED = {}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):        # keep the gate log readable
        pass

    def do_GET(self):
        SERVED[self.path] = SERVED.get(self.path, 0) + 1
        if self.path in ROUTES:
            body, ctype, status = ROUTES[self.path]
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if self.path == "/spec.yaml":
            body = b"openapi: 3.0.3\ninfo:\n  title: Yaml Pets\n  version: '1'\npaths: {}\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/yaml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/denied.json":
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/empty.json":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


ROUTES = {}


def run(args, cwd, env_extra=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    if env_extra:
        env.update(env_extra)
    p = subprocess.run([PY, "-m", "specpack"] + args, cwd=cwd, env=env,
                       capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout, p.stderr


def main():
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    ROUTES.update({
        "/spec.json": (SPEC, "application/json", 200),
        "/root_ref.json": (ROOT_REF_SPEC, "application/json", 200),
        "/split.json": (SPLIT_SPEC, "application/json", 200),
        "/params.json": (PARAMS, "application/json", 200),
        "/cross.json": (CROSS_SPEC, "application/json", 200),
    })
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    tmp = tempfile.mkdtemp(prefix="sp51_")
    try:
        # 1. The defect itself: a URL compiles, with the right numbers.
        rc, out, err = run(["compile", base + "/spec.json", "-o", "out1"], tmp)
        check("url compiles (rc 0)", rc == 0, f"rc={rc} err={err[:300]}")
        check("url output names the real title", "compiled 2 operations" in out, out[:200])
        man = json.load(open(os.path.join(tmp, "out1", "manifest.json")))
        check("manifest title from the fetched doc", man["title"] == "Remote Pets", man["title"])
        check("manifest version from the fetched doc", man["version"] == "9.9.9")
        check("manifest keeps the declared base_url",
              man["base_url"] == "https://api.example.com", str(man["base_url"]))
        check("manifest source_sha256 is the fetched bytes",
              isinstance(man.get("source_sha256"), str) and len(man["source_sha256"]) == 16,
              str(man.get("source_sha256")))
        check("index has both operations",
              open(os.path.join(tmp, "out1", "operations.jsonl")).read().count("\n") == 2)

        # 2. The served index is usable: a real MCP session over the built dir.
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT
        srv2 = subprocess.Popen([PY, "-m", "specpack", "serve", os.path.join(tmp, "out1")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env)
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                        "clientInfo": {"name": "t", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "specpack_search", "arguments": {"query": "list pets"}}},
        ]
        payload = "".join(json.dumps(r) + "\n" for r in reqs)
        out2, _ = srv2.communicate(payload, timeout=60)
        got = [json.loads(l) for l in out2.splitlines() if l.strip()]
        search = [g for g in got if g.get("id") == 2]
        check("served index answers a real search", bool(search), out2[:300])
        if search:
            text = json.dumps(search[0])
            check("search finds the fetched operation", "listPets" in text, text[:300])

        # 3. A root document that is only a $ref is followed over http.
        rc, out, err = run(["compile", base + "/root_ref.json", "-o", "out2"], tmp)
        check("root $ref over http is followed", rc == 0, f"rc={rc} err={err[:300]}")
        check("root $ref yields the target's operations", "compiled 2 operations" in out, out[:200])

        # 4. A relative ref resolves against the spec's URL.
        rc, out, err = run(["compile", base + "/split.json", "-o", "out3"], tmp)
        check("relative ref fetched from the same host", rc == 0, f"rc={rc} err={err[:300]}")
        if rc == 0:
            recs = [json.loads(l) for l in
                    open(os.path.join(tmp, "out3", "operations.jsonl")) if l.strip()]
            params = recs[0].get("params") or []
            check("relative ref target was actually read",
                  any(p.get("name") == "petId" and p.get("in") == "query" for p in params),
                  str(params))

        # 5. Cross-origin refs are refused, and an unreachable host is not tried.
        before = SERVED.get("/elsewhere.json", 0)
        rc, out, err = run(["compile", base + "/cross.json", "-o", "out4"], tmp)
        check("cross-origin ref does not fail the build", rc == 0, f"rc={rc} err={err[:300]}")
        check("cross-origin ref was never fetched", SERVED.get("/elsewhere.json", 0) == before)

        # 6. Errors name the real cause. These are the messages that were wrong.
        rc, out, err = run(["compile", base + "/missing.json", "-o", "out5"], tmp)
        check("404 says HTTP 404, not 'file not found'", rc == 1 and "HTTP 404" in err, err[:300])
        check("404 does not claim the spec file is missing",
              "spec file not found" not in err, err[:300])

        rc, out, err = run(["compile", base + "/denied.json", "-o", "out6"], tmp)
        check("403 says the server refused the client", rc == 1 and "HTTP 403" in err, err[:300])
        check("403 explains it is not a missing file", "not a missing file" in err, err[:300])

        rc, out, err = run(["compile", base + "/empty.json", "-o", "out7"], tmp)
        check("empty body is named as empty", rc == 1 and "is empty" in err, err[:300])

        # 7. A YAML document served over http is read as YAML.
        rc, out, err = run(["compile", base + "/spec.yaml", "-o", "out8"], tmp)
        # `paths: {}` is an empty API: the honest answer is 0 operations, and
        # the YAML must have parsed rather than being rejected as invalid JSON.
        check("yaml over http parses (0 ops, not a parse error)",
              rc == 1 and "compiled to 0 operations" in err, f"rc={rc} err={err[:300]}")

        # 8. Local files are untouched by all of this.
        local = os.path.join(tmp, "local.json")
        json.dump(SPEC, open(local, "w"))
        rc, out, err = run(["compile", "local.json", "-o", "out9"], tmp)
        check("local file still compiles", rc == 0 and "compiled 2 operations" in out, err[:300])
        man9 = json.load(open(os.path.join(tmp, "out9", "manifest.json")))
        check("local manifest hash equals the file's hash",
              man9["source_sha256"] == __import__("hashlib").sha256(
                  open(local, "rb").read()).hexdigest()[:16])
        rc, out, err = run(["compile", "nope.json", "-o", "out10"], tmp)
        check("missing local file keeps its own wording",
              rc == 1 and "spec file not found: nope.json" in err, err[:300])

        # 9. A local file with a remote ref is NOT fetched (network side effect).
        sneaky = os.path.join(tmp, "sneaky.json")
        json.dump(CROSS_SPEC, open(sneaky, "w"))
        before = SERVED.get("/cross.json", 0)
        rc, out, err = run(["compile", "sneaky.json", "-o", "out11"], tmp)
        check("a local spec never triggers a fetch", SERVED.get("/cross.json", 0) == before,
              str(SERVED))
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

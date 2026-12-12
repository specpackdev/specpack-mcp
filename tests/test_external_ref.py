#!/usr/bin/env python3
"""Gate test: a spec split across files must compile, or fail loudly.

Measured before this was written (cycle 28): a root document whose path items
are external `$ref`s compiled to **0 operations with exit 0** — a green command
producing a server that answers "no matches" to every query, with nothing to
read. External `$ref` is not exotic: it is how large APIs are authored
(`paths/*.yaml`, `components/schemas/*.yaml`) before anyone bundles them.

Checks:
 1. a path item behind an external ref yields its operations
 2. a schema behind a cross-file ref produces a real type, not "any"
 3. the same `#/Pet` name in two files resolves against the owning file, not
    the root (this is what a naive "one global doc" fix gets wrong)
 4. nested refs keep their own base directory (paths/ -> ../schemas/)
 5. a root document that is itself a `$ref` is followed
 6. a missing external file is a hard error, not an empty index
 7. a remote (http) ref is never fetched, and the error names it
 8. the same multi-file spec compiles byte-identically twice
 9. an ordinary inline spec still compiles unchanged (no false alarm)
10. the empty-index error reaches the CLI as one line on stderr, exit 1,
    with no traceback
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}" + (f"  [{detail}]" if detail else ""))
    else:
        fail += 1
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))


def build(files, root_name="openapi.json"):
    d = tempfile.mkdtemp(prefix="xref-gate-")
    for rel, content in files.items():
        p = os.path.join(d, rel)
        os.makedirs(os.path.dirname(p) or d, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content, indent=2))
    return d


def compile_(d, root_name="openapi.json", out="index"):
    out_dir = os.path.join(d, out)
    p = subprocess.run([sys.executable, "-m", "specpack", "compile",
                        os.path.join(d, root_name), "-o", out_dir],
                       cwd=ROOT, capture_output=True, text=True, timeout=180)
    ops, manifest = [], {}
    ops_path = os.path.join(out_dir, "operations.jsonl")
    if os.path.exists(ops_path):
        with open(ops_path, encoding="utf-8") as f:
            ops = [json.loads(l) for l in f if l.strip()]
    mp = os.path.join(out_dir, "manifest.json")
    if os.path.exists(mp):
        manifest = json.load(open(mp, encoding="utf-8"))
    return p, ops, ops_path, manifest


# ---------------------------------------------------------------- the real shape
d = build({
    "openapi.json": {
        "openapi": "3.0.3",
        "info": {"title": "Split", "version": "1"},
        "servers": [{"url": "https://api.example.com"}],
        "paths": {"/pets": {"$ref": "paths/pets.json"},
                  "/toys": {"$ref": "paths/toys.json"}},
        "components": {"securitySchemes": {
            "key": {"type": "apiKey", "in": "header", "name": "X-Key"}}},
        "security": [{"key": []}],
    },
    "paths/pets.json": {
        "post": {
            "operationId": "createPet",
            "parameters": [{"$ref": "../params.json#/limit"}],
            "requestBody": {"required": True, "content": {"application/json": {
                "schema": {"$ref": "../schemas/pet.json#/Pet"}}}},
            "responses": {"201": {"description": "created"}},
        }
    },
    "paths/toys.json": {
        "post": {
            "operationId": "createToy",
            "requestBody": {"required": True, "content": {"application/json": {
                "schema": {"$ref": "../schemas/toy.json#/Pet"}}}},
            "responses": {"201": {"description": "created"}},
        }
    },
    # Same pointer name, different content per file. A global-document
    # implementation gets one of these wrong.
    "schemas/pet.json": {"Pet": {"type": "object", "properties": {
        "name": {"type": "string"}, "age": {"type": "integer"}}}},
    "schemas/toy.json": {"Pet": {"type": "object", "properties": {
        "squeaky": {"type": "boolean"}}}},
    "params.json": {"limit": {"name": "limit", "in": "query",
                              "schema": {"type": "integer"}}},
})

p, ops, ops_path, manifest = compile_(d)
by_id = {o["id"]: o for o in ops}
check("split spec compiles (was: 0 operations, exit 0)",
      p.returncode == 0 and len(ops) == 2, f"exit={p.returncode} ops={len(ops)}")
check("cross-file schema ref yields a real type",
      "name" in (((by_id.get("createPet") or {}).get("body") or {}).get("type") or ""),
      ((by_id.get("createPet") or {}).get("body") or {}).get("type"))
check("same pointer name in two files resolves per owning file",
      "squeaky" in (((by_id.get("createToy") or {}).get("body") or {}).get("type") or "")
      and "name" not in (((by_id.get("createToy") or {}).get("body") or {}).get("type") or ""),
      ((by_id.get("createToy") or {}).get("body") or {}).get("type"))
pet_params = (by_id.get("createPet") or {}).get("params") or []
check("nested ref keeps its own base dir (paths/ -> ../params.json)",
      len(pet_params) == 1 and pet_params[0]["name"] == "limit"
      and pet_params[0]["type"] == "integer", str(pet_params))
check("root security still reaches the manifest",
      (manifest.get("security") or {}).get("alts") == [["key"]],
      str(manifest.get("security")))

h1 = hashlib.sha256(open(ops_path, "rb").read()).hexdigest()
p2, _, ops_path2, _ = compile_(d, out="index2")
h2 = hashlib.sha256(open(ops_path2, "rb").read()).hexdigest()
check("multi-file compile is byte-deterministic", p2.returncode == 0 and h1 == h2, h1[:16])

# ---------------------------------------------------------------- root is a $ref
dr = build({"openapi.json": {"$ref": "./real/api.json"},
            "real/api.json": {"openapi": "3.0.3", "info": {"title": "Ind", "version": "1"},
                              "paths": {"/a": {"get": {"operationId": "getA",
                                                       "responses": {"200": {"description": "ok"}}}}}}})
p3, ops3, _, _ = compile_(dr)
check("a root document that is itself a $ref is followed",
      p3.returncode == 0 and len(ops3) == 1, f"exit={p3.returncode} ops={len(ops3)}")

# ---------------------------------------------------------------- hard failures
dm = build({"openapi.json": {"openapi": "3.0.3", "info": {"title": "M", "version": "1"},
                             "paths": {"/x": {"$ref": "paths/nope.json"}}}})
p4, ops4, _, _ = compile_(dm)
check("missing external file is a hard error, not an empty index",
      p4.returncode == 1 and len(ops4) == 0 and "0 operations" in p4.stderr,
      f"exit={p4.returncode}")

drm = build({"openapi.json": {"openapi": "3.0.3", "info": {"title": "R", "version": "1"},
                              "paths": {"/x": {"$ref": "https://example.invalid/p.json#/x"}}}})
p5, _, _, _ = compile_(drm)
check("remote ref is never fetched and the error names it",
      p5.returncode == 1 and "example.invalid" in p5.stderr, f"exit={p5.returncode}")
check("the empty-index error is one line, no traceback",
      "Traceback" not in p5.stderr and p5.stderr.startswith("specpack: "),
      (p5.stderr.splitlines() or [""])[0][:80])

# ---------------------------------------------------------------- no false alarm
dc = build({"openapi.json": {"openapi": "3.0.3", "info": {"title": "I", "version": "1"},
                             "paths": {"/a": {"get": {"operationId": "getA",
                                                      "responses": {"200": {"description": "ok"}}}}}}})
p6, ops6, _, _ = compile_(dc)
check("ordinary inline spec compiles unchanged",
      p6.returncode == 0 and len(ops6) == 1, f"exit={p6.returncode}")

print(f"\n{ok}/{ok + fail} checks passed")
sys.exit(0 if fail == 0 else 1)

#!/usr/bin/env python3
"""Cycle 46: OpenAPI 3.1 — webhook-only documents, and union `type` arrays.

Two defects, both measured on real published specs before any edit.

D1. OpenAPI 3.1 added `webhooks`. A document may declare ONLY callbacks and no
    `paths` at all. Measured on the 96 published 3.1 specs in the apis.guru
    list: 9 are exactly that shape (all Adyen notification services). `compile`
    answered every one of them with

        the document has no operations this build can see: check that each
        path/item is an inline definition or a file-local $ref, and that no
        external $ref target is missing.

    which is a false accusation: those files have no broken `$ref` at all. The
    correct behaviour is still to refuse (a server that can call nothing is a
    dead end), but to name the real reason and say the file is fine.

D2. JSON Schema lets `type` be an array and order carries no meaning, so
    ["null","string"] == ["string","null"]. `type_summary` took t[0] and so
    reported the literal string "null" for the first order — a caller reading
    `"type": "null"` would treat the parameter as nothing but null.

Every check here reads what the compiler actually produced or printed.
The negative controls re-create the pre-fix behaviour and require failure, so
these tests cannot pass against the old code.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PY = sys.executable

PASS = FAIL = 0


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}" + (f"  [{extra}]" if extra else ""))


def run_compile(doc, monkeypatch_src=None):
    """Compile `doc`; optionally run with a patched copy of compile.py."""
    d = tempfile.mkdtemp(prefix="oas31t_")
    spec = os.path.join(d, "spec.json")
    out = os.path.join(d, "idx")
    with open(spec, "w") as f:
        json.dump(doc, f)
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    if monkeypatch_src:
        # A shadow package: same name, patched file, imported instead of the tree.
        shadow = os.path.join(d, "shadow")
        shutil.copytree(os.path.join(ROOT, "specpack"), os.path.join(shadow, "specpack"))
        target = os.path.join(shadow, "specpack", "compile.py")
        src = open(target).read()
        patched = src.replace(*monkeypatch_src)
        assert patched != src, "negative control: patch did not apply"
        open(target, "w").write(patched)
        env["PYTHONPATH"] = shadow
    r = subprocess.run([PY, "-m", "specpack", "compile", spec, "-o", out],
                       capture_output=True, text=True, env=env,
                       # `python -m` puts the CWD first on sys.path, so a shadow
                       # package must be the CWD or the real tree wins and the
                       # negative control silently tests the fixed code — the
                       # exact "control that proves nothing" failure recorded in
                       # cycles 29/35. Spec and out paths are absolute.
                       cwd=os.path.join(d, "shadow") if monkeypatch_src else None)
    recs = []
    ops = os.path.join(out, "operations.jsonl")
    if os.path.exists(ops):
        recs = [json.loads(line) for line in open(ops)]
    shutil.rmtree(d, ignore_errors=True)
    return r, recs


# Verbatim shape of adyen.com BalancePlatformPaymentNotification-v1 (3.1.0):
# no `paths` key at all, only `webhooks`.
WEBHOOK_ONLY = {
    "openapi": "3.1.0",
    "info": {"title": "Payment Notification", "version": "1"},
    "servers": [{"url": "https://balanceplatform-api-test.adyen.com/bcl/v2"}],
    "webhooks": {
        "balancePlatform.incomingTransfer.created": {"post": {
            "summary": "Incoming transfer created",
            "requestBody": {"content": {"application/json": {"schema": {
                "type": "object", "properties": {"id": {"type": "string"}}}}}},
            "responses": {"200": {"description": "ok"}}}},
        "balancePlatform.outgoingTransfer.created": {"post": {
            "summary": "Outgoing transfer created",
            "responses": {"200": {"description": "ok"}}}},
    },
    "components": {"schemas": {}},
}

# A document with `paths` AND `webhooks` must keep compiling the paths only.
MIXED = {
    "openapi": "3.1.0",
    "info": {"title": "Mixed", "version": "1"},
    "servers": [{"url": "https://api.mixed.invalid"}],
    "paths": {"/things": {"get": {"operationId": "listThings",
                                 "responses": {"200": {"description": "ok"}}}}},
    "webhooks": {"thing.created": {"post": {"responses": {"200": {"description": "ok"}}}}},
}

UNIONS = {
    "openapi": "3.1.0",
    "info": {"title": "Union", "version": "1"},
    "servers": [{"url": "https://api.union.invalid"}],
    "paths": {"/things": {
        "post": {
            "operationId": "createThing",
            "requestBody": {"content": {"application/json": {"schema": {
                "type": "object",
                "properties": {
                    "a_null_first": {"type": ["null", "string"]},
                    "b_string_first": {"type": ["string", "null"]},
                    "c_null_array": {"type": ["null", "array"], "items": {"type": "string"}},
                    "d_null_number": {"type": ["null", "number"]},
                    "e_null_object": {"type": ["object", "null"], "properties": {"k": {"type": "string"}}},
                    "f_only_null": {"type": ["null"]},
                }}}}},
            "responses": {"200": {"description": "ok"}},
        },
        "get": {
            "operationId": "listThings",
            "parameters": [
                {"name": "q", "in": "query", "schema": {"type": ["null", "string"]}},
                {"name": "n", "in": "query", "schema": {"type": ["null", "integer"]}},
            ],
            "responses": {"200": {"description": "ok"}},
        },
    }},
}

print("D1 — webhook-only OpenAPI 3.1 document")
r, recs = run_compile(WEBHOOK_ONLY)
check("refuses instead of writing an empty index", r.returncode != 0, f"rc={r.returncode}")
check("writes no index file", recs == [])
check("names webhooks as the reason", "webhooks" in r.stderr, r.stderr[:200])
check("states the webhook count", "2 `webhooks`" in r.stderr, r.stderr[:200])
check("states nobody is wrong with $refs", "$refs" in r.stderr and "nothing is wrong" in r.stderr,
      r.stderr[:300])
check("does NOT tell the user to check for missing external refs",
      "external $ref target is missing" not in r.stderr, r.stderr[:300])

print("\nD1b — negative control: pre-fix message must be rejected by the checks above")
NEG = ("webhooks = doc.get(\"webhooks\") or {}",
       "webhooks = {}  # negative control: pre-fix behaviour")
r_old, _ = run_compile(WEBHOOK_ONLY, monkeypatch_src=NEG)
check("negative control still fails to compile", r_old.returncode != 0)
check("negative control shows the old false accusation",
      "external $ref target is missing" in r_old.stderr, r_old.stderr[:300])
check("negative control would FAIL the 'names webhooks' check",
      "webhooks" not in r_old.stderr, r_old.stderr[:300])

print("\nD1d — a single webhook must not print '1 webhooks (1 callback operations)'")
SINGLE = {
    "openapi": "3.1.0",
    "info": {"title": "One", "version": "1"},
    "webhooks": {"thing.created": {"post": {"responses": {"200": {"description": "ok"}}}}},
}
r_one, _ = run_compile(SINGLE)
check("refuses", r_one.returncode != 0)
check("singular webhook", "1 `webhook`" in r_one.stderr, r_one.stderr[:200])
check("singular operation", "(1 callback operation)" in r_one.stderr, r_one.stderr[:250])
check("no plural misagreement", "only 1 `webhook` (1 callback operation)" in r_one.stderr
      and "callback operations" not in r_one.stderr, r_one.stderr[:250])

print("\nD1c — a document with paths AND webhooks compiles its paths (webhooks not counted)")
r, recs = run_compile(MIXED)
check("compiles", r.returncode == 0, r.stderr[:200])
check("exactly one operation (the path, not the webhook)", len(recs) == 1, f"n={len(recs)}")
check("the operation is the path's", recs and recs[0]["id"] == "listThings",
      recs[0]["id"] if recs else "none")

print("\nD2 — union `type` arrays must not print the literal string \"null\"")
r, recs = run_compile(UNIONS)
check("compiles", r.returncode == 0, r.stderr[:300])
by_id = {rec["id"]: rec for rec in recs}
get = by_id.get("listThings") or {}
post = by_id.get("createThing") or {}
qtype = next((p["type"] for p in get.get("params", []) if p["name"] == "q"), None)
ntype = next((p["type"] for p in get.get("params", []) if p["name"] == "n"), None)
check("[\"null\",\"string\"] param reports string, not null", qtype == "string", repr(qtype))
check("[\"null\",\"integer\"] param reports integer, not null", ntype == "integer", repr(ntype))

body_type = (post.get("body") or {}).get("type") or ""
check("null-first string property reports string", "a_null_first:string" in body_type, body_type)
check("null-last string property agrees with it",
      "a_null_first:string" in body_type and "b_string_first:string" in body_type, body_type)
check("null-first array property keeps its item type", "c_null_array:string[]" in body_type, body_type)
check("null-first number property reports number", "d_null_number:number" in body_type, body_type)
check("null-last object property still reports its shape",
      "e_null_object:{" in body_type and "k:string" in body_type, body_type)
check("a field that is ONLY null still reports null", "f_only_null:null" in body_type, body_type)

print("\nD2b — negative control: pre-fix t[0] must be caught")
r_old, recs_old = run_compile(
    UNIONS,
    monkeypatch_src=('non_null = [x for x in t if str(x) != "null"]\n        t = str(non_null[0]) if non_null else "null"',
                     't = t[0] if t else None  # negative control: pre-fix'),
)
old_by = {rec["id"]: rec for rec in recs_old}
old_q = next((p["type"] for p in old_by.get("listThings", {}).get("params", [])
              if p["name"] == "q"), None)
old_body = (old_by.get("createThing", {}).get("body") or {}).get("type") or ""
check("pre-fix code is still importable and compiles", r_old.returncode == 0, r_old.stderr[:200])
check("pre-fix code reports the literal \"null\" (so the checks above are not vacuous)",
      old_q == "null", repr(old_q))
check("pre-fix code is rejected by the string check", old_q != "string")
check("pre-fix code is rejected by the body check", "a_null_first:string" not in old_body, old_body)

print(f"\n{PASS}/{PASS + FAIL} checks passed")
sys.exit(0 if FAIL == 0 else 1)

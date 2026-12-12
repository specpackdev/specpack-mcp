#!/usr/bin/env python3
"""specpack_call against a live API, and base-URL resolution per spec spelling.

Why this exists: until now every test stopped at `tools/list`, `search` and
`describe`. specpack_call had never once built a URL for a real request. That
hid a total failure: the index stored only `"/pet/{petId}"` for Swagger 2.0
specs and for relative `servers`, so every call would have died inside urllib
with "unknown url type" — for the two most common shapes of published spec.

Part 1 is offline and always runs (base URL resolution, error paths).
Part 2 issues real HTTP requests; skip with SPECPACK_OFFLINE=1.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from specpack.compile import compile_spec, resolve_base_url  # noqa: E402
from specpack.mcp_server import Index, perform_call  # noqa: E402

WILD = ROOT / "specs" / "wild"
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


# ------------------------------------------------------------ part 1: resolution
def part1():
    print("[1] base URL resolution, per spec spelling")

    # Swagger 2.0: schemes + host + basePath (this is what petstore v2 looks like)
    doc = {"swagger": "2.0", "host": "petstore.swagger.io", "basePath": "/v2",
           "schemes": ["http", "https"], "paths": {}}
    check(resolve_base_url(doc) == "https://petstore.swagger.io/v2",
          "swagger2 host+basePath -> https preferred",
          resolve_base_url(doc))

    doc = {"swagger": "2.0", "host": "httpbin.org", "basePath": "/", "schemes": ["https"]}
    check(resolve_base_url(doc) == "https://httpbin.org",
          "swagger2 basePath '/' is not doubled", resolve_base_url(doc))

    doc = {"swagger": "2.0", "host": "api.example.com"}
    check(resolve_base_url(doc) == "https://api.example.com",
          "swagger2 host alone -> https default", resolve_base_url(doc))

    # OpenAPI 3.x with server variables
    doc = {"openapi": "3.1.0",
           "servers": [{"url": "https://{env}.example.com/v1",
                        "variables": {"env": {"default": "api"}}}]}
    check(resolve_base_url(doc) == "https://api.example.com/v1",
          "openapi3 {var} substituted from variables.default", resolve_base_url(doc))

    # Relative server url: no host anywhere -> must stay None-ish/relative, never invented
    doc = {"openapi": "3.0.4", "servers": [{"url": "/api/v3"}]}
    check(resolve_base_url(doc) == "/api/v3",
          "relative servers url is returned unchanged, not guessed", resolve_base_url(doc))

    doc = {"swagger": "2.0", "paths": {}}
    check(resolve_base_url(doc) is None, "no host and no servers -> None",
          resolve_base_url(doc))

    # explicit override still wins
    doc = {"swagger": "2.0", "host": "wrong.example.com", "paths": {}}
    check(resolve_base_url(doc, [{"url": "https://right.example.com"}]) ==
          "https://right.example.com",
          "--base-url override wins over spec host", resolve_base_url(doc, [{"url": "https://right.example.com"}]))

    # compiled petstore v2 index must now carry the real absolute URL
    tmp = tempfile.mkdtemp()
    compile_spec(str(WILD / "petstore_v2.json"), tmp)
    idx = Index(tmp)
    op = next(r for r in idx.ops if "{petId}" in r["p"] and r["m"] == "GET")
    check(op["url"].startswith("https://petstore.swagger.io/v2/"),
          "compiled swagger2 index has absolute operation url", op["url"])

    # a relative spec must refuse the call with a fix, not a urllib traceback
    tmp2 = tempfile.mkdtemp()
    compile_spec(str(WILD / "kubernetes.json"), tmp2)
    idx2 = Index(tmp2)
    os.environ["SPECPACK_ALLOW_CALLS"] = "1"
    anyop = idx2.ops[0]
    res = perform_call(idx2, anyop["id"])
    check("error" in res and "no absolute base URL" in res["error"],
          "relative-base call refuses with an explanation", res)
    check("fix" in res and "--base-url" in res["fix"],
          "refusal tells the user how to fix it", res.get("fix"))
    check("Traceback" not in json.dumps(res), "refusal carries no traceback")


# ------------------------------------------------------- part 2: real requests
def part2():
    print("[2] real HTTP calls through specpack_call")
    os.environ["SPECPACK_ALLOW_CALLS"] = "1"

    tmp = tempfile.mkdtemp()
    compile_spec(str(WILD / "httpbin.json"), tmp)
    idx = Index(tmp)
    get_op = next(r for r in idx.ops if r["p"] == "/get" and r["m"] == "GET")
    res = perform_call(idx, get_op["id"], query={"specpack": "cycle7"})
    check(res.get("status") == 200, "GET https://httpbin.org/get -> 200",
          json.dumps(res)[:300])
    echoed = (res.get("body") or {}).get("args", {}).get("specpack")
    check(echoed == "cycle7", "query params reach the server and are echoed",
          f"args={echoed!r}")

    # POST with a JSON body: proves body path and content-type, not just GET
    post_op = next(r for r in idx.ops if r["p"] == "/post" and r["m"] == "POST")
    res = perform_call(idx, post_op["id"], body={"hello": "world"})
    sent = (res.get("body") or {}).get("json") or {}
    check(res.get("status") == 200 and sent.get("hello") == "world",
          "POST body is sent as JSON and echoed back",
          f"status={res.get('status')} body={str(sent)[:120]}")

    # path parameters: /anything/{x} style, real quote() path
    pet = tempfile.mkdtemp()
    compile_spec(str(WILD / "petstore_v2.json"), pet)
    pidx = Index(pet)
    op = next(r for r in pidx.ops if r["m"] == "GET" and r["p"] == "/pet/{petId}")
    res = perform_call(pidx, op["id"], path_params={"petId": "1"})
    check(res.get("status") in (200, 404),
          "path param substituted, request actually left the box",
          json.dumps(res)[:300])
    check("petstore.swagger.io/v2/pet/1" in str(res.get("url")),
          "final URL is the absolute petstore v2 URL", res.get("url"))

    # missing path param must not hit the network
    res = perform_call(pidx, op["id"])
    check("missing path params" in json.dumps(res), "missing path param refused locally",
          json.dumps(res)[:200])


def main():
    print(f"specpack_call / base URL  ({sys.version.split()[0]})")
    part1()
    if os.environ.get("SPECPACK_OFFLINE") == "1":
        print("[2] skipped (SPECPACK_OFFLINE=1)")
    else:
        part2()
    print(f"\n{count - len(fails)}/{count} passed")
    if fails:
        print("FAILED: " + "; ".join(fails))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

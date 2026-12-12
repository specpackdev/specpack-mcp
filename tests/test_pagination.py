#!/usr/bin/env python3
"""An oversize list response must come back usable, not as a dead end.

Cycle 17 made truncation *report* itself. Reporting was not enough: measured on
the real GitHub API, `repos/list-commits` with per_page=100 is 432,373 bytes, so
the call returned zero usable items and a hint telling the agent to do by hand
what the server could do itself. 22% of both indexes (285/1,294 GitHub,
133/612 Stripe) declare a page-size parameter — so the retry is derivable from
the spec.

Pinned here:
  1. an oversize call retries with a SMALLER page the spec declares, and returns
     a real parsed body plus a `paging` note saying it is a page, not everything
  2. the retry only uses parameter names the operation declares — an API with
     no page-size param is never sent an invented one
  3. attempts are bounded; an endpoint that is always too big ends as an honest
     `truncated` with the attempts recorded, never as a hang
  4. `response_bytes` is the TRUE size even when the server sends no
     Content-Length (the case cycle 17 could only report as ">200000")
  5. a normal small response carries no `paging` key — the note is paid only
     when the situation occurs
"""
import json
import os
import pathlib
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from specpack.compile import compile_spec  # noqa: E402
from specpack.mcp_server import MAX_BODY, PAGE_RETRIES, PAGE_SIZE_PLAN, Index, perform_call  # noqa: E402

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


def rows(n, pad=60):
    return [{"id": i, "text": "x" * pad} for i in range(n)]


# /paged honours a page-size query param, exactly like GitHub's per_page.
# /always ignores every parameter and always returns an oversize body.
ROUTES = {"paged": 0, "always": MAX_BODY * 2}
HITS = []


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        from urllib.parse import parse_qs, urlparse
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        HITS.append(self.path)
        if u.path.startswith("/paged"):
            size = int(qs.get("per_page", ["4000"])[0])
            body = json.dumps(rows(size)).encode()
        elif u.path.startswith("/always"):
            body = json.dumps(rows(4000)).encode()
        elif u.path.startswith("/nopage"):
            body = json.dumps(rows(4000)).encode()
        elif u.path.startswith("/small"):
            body = json.dumps({"ok": True}).encode()
        else:
            body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if not u.path.startswith("/always"):
            # /always omits Content-Length on purpose: the true size must be
            # counted, not read off a header.
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def make_index(base):
    def op(oid, path, params=None):
        p = {"get": {"operationId": oid, "summary": oid, "responses": {"200": {"description": "ok"}}}}
        if params:
            p["get"]["parameters"] = params
        return p

    paging = [
        {"name": "per_page", "in": "query", "required": False, "schema": {"type": "integer"}, "default": 100},
        {"name": "page", "in": "query", "required": False, "schema": {"type": "integer"}, "default": 1},
    ]
    spec = {
        "openapi": "3.0.0",
        "info": {"title": "paging", "version": "1"},
        "servers": [{"url": base}],
        "paths": {
            "/paged": op("getPaged", "/paged", paging),
            "/always": op("getAlways", "/always", paging),
            "/nopage": op("getNopage", "/nopage"),
            "/small": op("getSmall", "/small", paging),
        },
    }
    d = tempfile.mkdtemp()
    f = pathlib.Path(d) / "paging.json"
    f.write_text(json.dumps(spec))
    out = tempfile.mkdtemp()
    compile_spec(str(f), out)
    return Index(out)


def main():
    print(f"specpack_call auto-pagination  ({sys.version.split()[0]})")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    idx = make_index(base)
    os.environ["SPECPACK_ALLOW_CALLS"] = "1"
    try:
        # ------------------------------------------------- 1. the core behaviour
        print("[1] oversize response, page-size param declared by the spec")
        HITS.clear()
        res = perform_call(idx, "getPaged")
        check(res.get("status") == 200, "status 200 preserved", res.get("status"))
        check(isinstance(res.get("body"), list) and len(res["body"]) > 0,
              "a real parsed body comes back, not a preview", type(res.get("body")).__name__)
        check("truncated" not in res, "no `truncated` flag when a page was served", list(res))
        pg = res.get("paging") or {}
        check(pg.get("param") == "per_page", "paging names the param the spec declares", pg)
        check(pg.get("value") in PAGE_SIZE_PLAN, "the served page size is one of the plan", pg.get("value"))
        check(pg.get("requested_was_too_large") is True,
              "paging says the requested page was too large", pg)
        check("not the whole collection" in str(pg.get("note")),
              "note does not pretend the page is everything", str(pg.get("note"))[:80])
        check(len(HITS) >= 2, "more than one request was made (retry happened)", HITS)
        check(any("per_page=" in h for h in HITS[-1:]),
              "the final request carried the smaller page", HITS[-1:])
        check("page=1" not in HITS[-1], "no page-number param invented on the retry", HITS[-1])
        check(all(h.count("per_page=") <= 1 for h in HITS),
              "no query param is sent twice (a duplicated key changes the request)",
              [h for h in HITS if h.count("per_page=") > 1])

        # ------------------------------------------- 2. no invented parameters
        print("[2] operation declares no page-size param — never invent one")
        HITS.clear()
        res = perform_call(idx, "getNopage")
        check(res.get("truncated") is True, "still reported as truncated", list(res))
        check("body" not in res, "no fragment passed off as body", list(res))
        check(len(HITS) == 1, "exactly one request: no speculative retry", len(HITS))
        check(all("per_page" not in h for h in HITS),
              "per_page never sent to an API that does not declare it", HITS)
        check("no page-size parameter" in str(res.get("hint")),
              "hint says why a retry was impossible", str(res.get("hint"))[:90])

        # ------------------------------------------------------- 3. bounded
        print("[3] endpoint that is always too big — attempts must stay bounded")
        HITS.clear()
        res = perform_call(idx, "getAlways")
        check(res.get("truncated") is True, "ends as an honest truncated", list(res))
        check("body" not in res, "no body when nothing usable was fetched", list(res))
        check(len(HITS) <= PAGE_RETRIES + 1,
              f"at most {PAGE_RETRIES + 1} requests (was {len(HITS)})", len(HITS))
        check(isinstance(res.get("paged_attempts"), list) and res["paged_attempts"],
              "attempts are recorded, not hidden", res.get("paged_attempts"))

        # ---------------------------------- 4. true size without Content-Length
        print("[4] true byte count with no Content-Length header")
        check(isinstance(res.get("response_bytes"), int),
              "response_bytes is an integer, not '>200000'", res.get("response_bytes"))
        check(res.get("response_bytes", 0) > MAX_BODY,
              "and it is larger than the cap", res.get("response_bytes"))

        # -------------------------------------------- 5. normal path untouched
        print("[5] ordinary small response")
        res = perform_call(idx, "getSmall")
        check(res.get("body") == {"ok": True}, "small body parses", res.get("body"))
        check("paging" not in res, "no `paging` key on a complete response", list(res))
        check("truncated" not in res, "no truncated flag on a complete response", list(res))

        # ------------------------------- 6. caller's own small page respected
        print("[6] caller already asked for a small page")
        res = perform_call(idx, "getPaged", None, {"per_page": 3})
        check(isinstance(res.get("body"), list) and len(res["body"]) == 3,
              "3 rows, as the caller asked", (res.get("body") or [])[:1])
        check("paging" not in res, "nothing to page: no `paging` key", list(res))
    finally:
        srv.shutdown()

    print(f"\n{count - len(fails)}/{count} passed")
    if fails:
        print("FAILED: " + "; ".join(fails))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

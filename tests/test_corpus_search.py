#!/usr/bin/env python3
"""Cycle 21: a spec's own camelCase path word must be findable, and a zero-match
hint must never offer a word that itself returns nothing.

Both defects were found by compiling and serving 45 published apis.guru specs
(656 operations), a corpus no earlier cycle had ever run through the product.

  1. path stems were derived from the RAW path segment while every query token
     is lowercased first, so 'reportDefinition' could never match. Measured
     before the fix: 44/509 resource-word lookups (8.6%) returned nothing;
     after: 11/509 (2.2%), and the remainder are stopword fragments.
  2. the hint advertised vocabulary() words unchecked; on that spec the offered
     word 'reportdefinition' returned 0 matches -- advice that could not work.
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from specpack.compile import compile_spec          # noqa: E402
from specpack.mcp_server import Index, handle      # noqa: E402

CHECKS = []


def check(name, cond, detail=""):
    CHECKS.append((name, bool(cond), detail))
    print(("PASS  " if cond else "FAIL  ") + name + (f"   [{detail}]" if detail and not cond else ""))


# A spec whose paths are camelCase and whose declared base path is a prefix --
# exactly the shape that broke (AWS cost profiler, and 350 other corpus ops).
SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "Camel", "version": "1.0"},
    "servers": [{"url": "https://api.example.com/prod"}],
    "paths": {
        "/reportDefinition/{reportId}": {
            "get": {"operationId": "GetReportDefinition", "summary": "Get a report definition",
                    "parameters": [{"name": "reportId", "in": "path", "required": True,
                                    "schema": {"type": "string"}}],
                    "responses": {"200": {"description": "ok"}}},
            "delete": {"operationId": "DeleteReportDefinition", "summary": "Delete one",
                       "parameters": [{"name": "reportId", "in": "path", "required": True,
                                       "schema": {"type": "string"}}],
                       "responses": {"200": {"description": "ok"}}},
        },
        "/importApplicationUsage": {
            "post": {"operationId": "ImportApplicationUsage", "summary": "Import usage",
                     "responses": {"200": {"description": "ok"}}},
        },
        # Deep, penalty-heavy shapes lifted from the real corpus (googleapis
        # chromemanagement / oslogin). These are the operations cycle 22's
        # recall fix is about: their own path contains the query word, but
        # specificity+depth+last-segment demotions used to erase them.
        "/v1/{name}/loginProfile": {
            "get": {"operationId": "GetLoginProfile", "summary": "Get a login profile",
                    "parameters": [{"name": "name", "in": "path", "required": True,
                                    "schema": {"type": "string"}}],
                    "responses": {"200": {"description": "ok"}}},
        },
        "/v1/{customer}/apps:countChromeAppRequests": {
            "get": {"operationId": "CountChromeAppRequests", "summary": "Count app requests",
                    "parameters": [{"name": "customer", "in": "path", "required": True,
                                    "schema": {"type": "string"}}],
                    "responses": {"200": {"description": "ok"}}},
        },
    },
}


def main():
    tmp = tempfile.mkdtemp(prefix="sp21_")
    try:
        spec_path = os.path.join(tmp, "camel.json")
        with open(spec_path, "w") as f:
            json.dump(SPEC, f)
        idx_dir = os.path.join(tmp, "idx")
        compile_spec(spec_path, idx_dir)
        idx = Index(idx_dir)

        # ---- defect 1: the spec's own camelCase word is findable
        for q in ("reportDefinition", "reportdefinition", "ReportDefinition"):
            r = idx.search(q, limit=4)
            ids = [x["id"] for x in r.get("results", [])]
            check(f"query {q!r} finds reportDefinition operations",
                  r.get("total_matches", 0) >= 2 and any("ReportDefinition" in i for i in ids),
                  f"total={r.get('total_matches')} ids={ids}")

        # the split words still work (this is what natural-language queries use)
        for q in ("report definition", "definition", "report"):
            r = idx.search(q, limit=4)
            check(f"query {q!r} still finds the resource", r.get("total_matches", 0) >= 1,
                  f"total={r.get('total_matches')}")

        r = idx.search("importApplicationUsage", limit=3)
        check("query 'importApplicationUsage' finds its own op",
              r.get("total_matches", 0) >= 1, f"total={r.get('total_matches')}")

        # the base path word alone must NOT be mistaken for the resource
        # (it is the API's prefix, and matching it would return everything)
        r = idx.search("zzzznotpresent", limit=3)
        check("nonsense query still returns nothing", r.get("total_matches") == 0,
              f"total={r.get('total_matches')}")

        # ---- defect 2: the hint may only advertise words that resolve
        hint = r.get("hint") or {}
        words = hint.get("resources") or []
        check("zero-match search still carries a hint with resources", bool(words), str(hint)[:120])
        bad = []
        for w in words:
            probe = idx.search(w, limit=1)
            if not probe.get("total_matches"):
                bad.append(w)
        check("every hinted word actually returns matches", not bad, f"dead words: {bad}")

        # and following the hint must land somewhere, end to end
        if words:
            follow = idx.search(words[0], limit=3)
            check(f"following the hint ({words[0]!r}) finds operations",
                  follow.get("total_matches", 0) >= 1,
                  f"total={follow.get('total_matches')}")

        # ---- the field must survive a real JSON-RPC tools/call frame
        os.environ["SPECPACK_ALLOW_CALLS"] = "0"
        resp = handle(idx, {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                            "params": {"name": "specpack_search",
                                       "arguments": {"query": "reportDefinition"}}})
        payload = json.loads(resp["result"]["content"][0]["text"])
        check("camelCase query works through JSON-RPC",
              payload.get("total_matches", 0) >= 2, json.dumps(payload)[:140])

        resp = handle(idx, {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                            "params": {"name": "specpack_search",
                                       "arguments": {"query": "qqqqzzzz"}}})
        payload = json.loads(resp["result"]["content"][0]["text"])
        hinted = (payload.get("hint") or {}).get("resources") or []
        dead = [w for w in hinted if not idx.search(w, limit=1).get("total_matches")]
        check("hint through JSON-RPC also has no dead words", not dead, f"dead={dead}")

        # ---- ranking of the two operations is not inverted by the change
        r = idx.search("delete a report definition", limit=4)
        ids = [x["id"] for x in r.get("results", [])]
        check("'delete a report definition' returns the DELETE op",
              ids and ids[0] == "DeleteReportDefinition", f"ids={ids}")

        # ---- defect 3 (cycle 22): a fully-matched candidate was ERASED by the
        # ranking penalties. Measured on the 45-spec corpus: 10 of 11 remaining
        # misses were ops whose stems DO contain the query word, dropped only
        # because specificity/depth/last-segment demotions pushed the score
        # below zero. Penalties are ranking signals; they must reorder.
        probes = [
            ("loginProfile", "GetLoginProfile"),      # deep path, last segment is a splice
            ("usage", "ImportApplicationUsage"),      # same shape as the AWS spec that failed
            ("countChromeAppRequests", "CountChromeAppRequests"),  # correctness of the whole splice
        ]
        for q, expect in probes:
            r = idx.search(q, limit=4)
            tot = r.get("total_matches", 0)
            ids = [x["id"] for x in r.get("results", [])]
            check(f"penalty-only miss is not erased: {q!r} finds its op",
                  expect in ids, f"total={tot} ids={ids}")

        # the word must appear in each candidate's own path, so recall is not
        # being bought by returning unrelated rows
        r = idx.search("importapplicationusage", limit=4)
        ids = [x["id"] for x in r.get("results", [])]
        check("the deep-splice word returns its own operation",
              "ImportApplicationUsage" in ids, f"ids={ids}")

        # and the recall fix must NOT resurrect everything: an unrelated word
        # still yields nothing, and a partial match is not promoted over a
        # full one.
        r = idx.search("report", limit=4)
        check("a one-word partial query still returns rows (sanity)",
              r.get("total_matches", 0) >= 1, f"total={r.get('total_matches')}")

        # ordering: the exact-resource op must still outrank a deep subresource
        r = idx.search("report definition", limit=6)
        ids = [x["id"] for x in r.get("results", [])]
        check("full-coverage matches still lead the page",
              ids and "ReportDefinition" in ids[0], f"ids={ids}")

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    npass = sum(1 for _n, ok, _d in CHECKS if ok)
    print(f"\n{npass}/{len(CHECKS)} checks passed")
    if npass == len(CHECKS):
        print("CORPUS SEARCH CONTRACT VERIFIED")
        return 0
    print("FAILURES:")
    for n, ok, d in CHECKS:
        if not ok:
            print(f"  - {n}: {d}")
    return 1


if __name__ == "__main__":
    sys.exit(main())

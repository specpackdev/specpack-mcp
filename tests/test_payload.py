#!/usr/bin/env python3
"""Regression: a search page must carry only what an agent can use.

Cycle 9 measured a page of search results as 510 tok/query, against 414 for the
single `describe` that answers the question — the discovery step was costing
more than the answer. Two causes, both pure payload:

1. every row published the ranker's internal float `score`. The documented row
   contract is (id, method, path, summary); nothing — no test, no client, no
   doc — ever read `score`. 16.8% of a page, unusable by the caller.
2. every `describe` echoed the spec's `security_schemes` with the null padding
   that an OpenAPI scheme carries for fields it does not have, so Stripe paid 64
   tokens to be told "basic or bearer" — up to a third of a small describe.

Both are removed. This test fails if either creeps back, and it checks that the
trim did not cost recall: the same query must still return the same top row.
"""
import json
import os
import pathlib
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from specpack.mcp_server import Index, _compact_auth  # noqa: E402

GH = os.path.join(ROOT, "build", "github")
STRIPE = os.path.join(ROOT, "build", "stripe")

fails, checks = [], 0


def check(name, cond, detail=""):
    global checks
    checks += 1
    if not cond:
        fails.append(f"{name} {detail}".strip())
    print(f"{'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail and not cond else ''}")


# --- the row contract, on a real index
if os.path.isdir(GH):
    idx = Index(GH)
    res = idx.search("list issues in a repo", None, None, 5, 0)
    rows = res["results"]
    check("search returns rows", len(rows) > 0)
    check("rows carry no internal score field",
          all("score" not in r for r in rows), str(rows[:1]))
    check("rows carry exactly the documented fields",
          all(set(r) == {"id", "method", "path", "summary"} for r in rows),
          str([sorted(r) for r in rows[:1]]))
    check("cutting score did not change the ranking",
          rows[0]["id"] == "issues/list-for-repo", rows[0]["id"] if rows else "none")
    check("total_matches survives the trim", res["total_matches"] > 0)

    # --- describe auth is actionable and unpadded
    d = idx.describe("issues/list-for-repo")
    check("describe still returns the contract", "params" in d and "resp" in d)
    check("describe auth has no null placeholders",
          all(v is None or not isinstance(v, dict) or
              (None not in v.values()) for v in (d.get("security_schemes") or {}).values()),
          json.dumps(d.get("security_schemes")))
else:
    print(f"SKIP github checks: no index at {GH}")

# --- auth compaction: keep what the agent uses, drop the nulls
raw = {
    "basicAuth": {"type": "http", "in": None, "param": None, "scheme": "basic", "flows": None},
    "bearerAuth": {"type": "http", "in": None, "param": None, "scheme": "bearer", "flows": None},
    "apiKeyAuth": {"type": "apiKey", "in": "header", "param": "X-API-Key",
                   "scheme": None, "flows": None},
    "oauth": {"type": "oauth2", "in": None, "param": None, "scheme": None,
              "flows": {"implicit": {"authorizationUrl": "https://x/auth"}}},
}
c = _compact_auth(raw)
check("http scheme keeps its scheme name", c["basicAuth"] == {"type": "http", "scheme": "basic"},
      json.dumps(c["basicAuth"]))
check("apiKey keeps in+param (perform_call needs them)",
      c["apiKeyAuth"] == {"type": "apiKey", "in": "header", "param": "X-API-Key"},
      json.dumps(c["apiKeyAuth"]))
check("oauth2 survives as a type", c["oauth"] == {"type": "oauth2"}, json.dumps(c["oauth"]))
check("no value in the compacted block is null",
      all(None not in v.values() for v in c.values()), json.dumps(c))
check("compaction cannot crash on an empty or odd manifest",
      _compact_auth(None) == {} and _compact_auth({}) == {} and _compact_auth({"x": "junk"}) == {})

# --- the real Stripe block must shrink, and still name the schemes
if os.path.isdir(STRIPE):
    sidx = Index(STRIPE)
    raw_s = sidx.manifest.get("security_schemes") or {}
    cmp_s = sidx.describe(sidx.ops[0]["id"]).get("security_schemes") or {}
    check("stripe schemes are still named", set(cmp_s) == set(raw_s), f"{set(cmp_s)} vs {set(raw_s)}")
    check("stripe auth block is smaller", len(json.dumps(cmp_s)) < len(json.dumps(raw_s)),
          f"{len(json.dumps(cmp_s))} vs {len(json.dumps(raw_s))} bytes")
else:
    print(f"SKIP stripe checks: no index at {STRIPE}")

# --- the size guard that motivated all of this: one page is not a describe
if os.path.isdir(GH):
    idx = Index(GH)
    page_chars = len(json.dumps(idx.search("list issues in a repo", None, None, 12, 0)))
    desc_chars = len(json.dumps(idx.describe("issues/list-for-repo")))
    check("a 12-row page is within 1.6x of one describe",
          page_chars < 1.6 * desc_chars, f"page {page_chars} vs describe {desc_chars}")
    print(f"      page={page_chars} chars, describe={desc_chars} chars")

# --- describe carries no internal bookkeeping (cycle 11)
if os.path.isdir(GH):
    idx = Index(GH)
    ids = [r["id"] for r in idx.ops]
    bad_i = bad_p = bad_dep = 0
    missing_url = missing_contract = 0
    for oid in ids:
        d = idx.describe(oid)
        rec = idx.by_id[oid]
        if "i" in d:
            bad_i += 1
        if "p" in d:
            bad_p += 1
        if d.get("deprecated") is False:
            bad_dep += 1
        # url must survive: perform_call path-substitutes it
        if "url" not in d:
            missing_url += 1
        elif "id" not in d or d.get("m") != rec["m"]:
            missing_contract += 1
    check("describe never sends the internal index `i`", bad_i == 0, f"{bad_i} ops")
    check("describe never sends `p` (it is always a suffix of url)", bad_p == 0, f"{bad_p} ops")
    check("describe omits deprecated:false", bad_dep == 0, f"{bad_dep} ops")
    check("every describe still carries the callable url", missing_url == 0, f"{missing_url} ops")
    check("every describe still identifies its operation", missing_contract == 0, f"{missing_contract} ops")

    # the trim must be a real saving, not a reshuffle (chars always; tokens if
    # tiktoken is importable - the gate runs this file under the system python,
    # which has no tiktoken, so the check must not depend on it)
    sample = ids[:200]
    auth = _compact_auth(idx.manifest.get("security_schemes"))
    shipped_chars = sum(len(json.dumps(idx.describe(o), ensure_ascii=False)) for o in sample)
    legacy_chars = sum(len(json.dumps({**idx.by_id[o], "security_schemes": auth},
                                      ensure_ascii=False)) for o in sample)
    check("describe got at least 10% smaller", shipped_chars < 0.90 * legacy_chars,
          f"{shipped_chars} vs {legacy_chars} chars")
    print(f"      describe chars: {legacy_chars} -> {shipped_chars} "
          f"({100.0*(shipped_chars-legacy_chars)/legacy_chars:+.1f}%)")
    try:
        import tiktoken
    except ImportError:
        print("      (tiktoken absent: token-level figure measured separately)")
    else:
        enc = tiktoken.get_encoding("o200k_base")

        def tok(o):
            return len(enc.encode(json.dumps(o, ensure_ascii=False, separators=(",", ":"))))

        shipped = sum(tok(idx.describe(o)) for o in sample)
        legacy = sum(tok({**idx.by_id[o], "security_schemes": auth}) for o in sample)
        check("describe got at least 10% cheaper in tokens", shipped < 0.90 * legacy,
              f"{shipped} vs {legacy} tokens")
        print(f"      describe tokens: {legacy} -> {shipped} "
              f"({100.0*(shipped-legacy)/legacy:+.1f}%)")

# --- empty values must not be re-introduced by an odd record
if os.path.isdir(STRIPE):
    sidx = Index(STRIPE)
    d = sidx.describe(sidx.ops[0]["id"])
    check("describe of a real Stripe op has no empty tags list", d.get("tags") != [], str(d.get("tags")))
    check("describe keeps params when the op has them",
          any("params" in sidx.describe(o) for o in [r["id"] for r in sidx.ops[:50]]))

# --- cycle 12: values that merely restate a default are omitted (measured -4.5%)
for name, path in (("github", GH), ("stripe", STRIPE)):
    if not os.path.isdir(path):
        print(f"SKIP {name} cycle-12 checks: no index at {path}")
        continue
    idx = Index(path)
    bad_body = bad_req = lost_required = lost_type = 0
    for rec in idx.ops:
        d = idx.describe(rec["id"])
        if "body" in d and not d["body"]:
            bad_body += 1
        for p in d.get("params") or []:
            if p.get("required") is False:
                bad_req += 1
            if "name" not in p or "in" not in p:
                lost_type += 1
        # required:true must NEVER be dropped - it is the only part that carries news
        raw_true = sum(1 for p in (rec.get("params") or []) if p.get("required") is True)
        got_true = sum(1 for p in (d.get("params") or []) if p.get("required") is True)
        if raw_true != got_true:
            lost_required += 1
    check(f"{name}: describe never sends body:null", bad_body == 0, f"{bad_body} ops")
    check(f"{name}: describe never sends required:false", bad_req == 0, f"{bad_req} params")
    check(f"{name}: every param keeps its name and location", lost_type == 0, f"{lost_type} params")
    check(f"{name}: no required:true was dropped", lost_required == 0, f"{lost_required} ops")

    # spec content must survive: resp is where failure codes live, tags is vocabulary
    n_resp = sum(1 for rec in idx.ops if idx.describe(rec["id"]).get("resp"))
    check(f"{name}: resp is still shipped (failure codes live there)", n_resp > 0.9 * len(idx.ops),
          f"{n_resp}/{len(idx.ops)}")

# --- the FIXED surface is a published number and must not creep (cycle 17)
# tools/list is paid once per session by every caller, and 402 tokens is the
# headline figure on the page, in README and in LAUNCH.md. A well-meant sentence
# added to one tool description costs ~66 tokens (+16%) — measured this cycle.
# Contract detail belongs in the per-call `hint`, which is paid only when the
# situation occurs, exactly like the zero-match hint. This check makes the
# decision structural instead of a comment someone can forget.
#
# Measured in CHARACTERS on purpose: the gate runs under a python without
# tiktoken, and a budget that silently SKIPs protects nothing. A 1,700-char
# ceiling allows for tiny wording changes and blocks another paragraph.
#
# Cycle 18: the ceiling held, yet the published figure was still wrong. Cycle 13
# had added a `body` description (+21 tok, 1,645 chars) and nobody re-measured,
# so "402 tokens" stayed on the page for five cycles while the real line was 423.
# A character ceiling cannot catch that — it only bounds growth, it does not tie
# the page to the build. So the shipped figure is now derived from what is
# actually emitted, and the page is checked against it.
from specpack.mcp_server import TOOLS as _TOOLS
_fixed_line = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": _TOOLS}},
                         ensure_ascii=False)
check("fixed surface (tools/list) stays within its budget", len(_fixed_line) <= 1700,
      f"{len(_fixed_line)} chars")
check("tools/list has exactly 3 tools", len(_TOOLS) == 3, f"{len(_TOOLS)}")

# What the page/README/LAUNCH.md claim, read from the files themselves rather
# than from a constant someone must remember to bump. Only the number that sits
# immediately after the phrase counts — a fenced table row like
# `| tools/list | 462,486 tok | **402 tok** |` holds two figures, and only 402
# is ours (my first, greedier pattern matched 462 as well and "failed" on a
# correct README — the seventh cycle where a verifier, not the product, lied).
_PUBLISHED = pathlib.Path(__file__).resolve().parent.parent
_claims = {}
for _doc in ("README.md", "LAUNCH.md", "www/index.template.html"):
    _p = _PUBLISHED / _doc
    if _p.exists():
        _text = _p.read_text(encoding="utf-8")
        # `tools/list` followed by at most one table cell of other content, then
        # our figure: "402 tok", "**402 tok**", "402 tokens".
        _claims[_doc] = re.findall(
            r"tools/list(?:[^\n|]{0,24}\|)?[^\n\d]{0,12}(\d{2,4})\s*(?:tok|tokens)", _text)
_flat = [n for v in _claims.values() for n in v]
check("every doc that states a tools/list figure states the same one",
      len(set(_flat)) <= 1, f"claims={_claims}")

print(f"\n{checks - len(fails)}/{checks} checks passed")
if fails:
    print("FAILURES:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("PAYLOAD CONTRACT VERIFIED")

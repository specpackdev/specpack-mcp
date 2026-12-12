#!/usr/bin/env python3
"""Regression tests for the SpecPack ranker — exact-endpoint matching.

History that matters: this suite used to credit a hit when the top row's id+path
merely *contained* the requested noun. That scored "create a refund" ->
PostRefundsRefund (POST /v1/refunds/{refund}, i.e. edit one refund) as correct,
and reported 19/19 while the true exact-endpoint score was 9/19. A test that
cannot tell a collection endpoint from an item endpoint does not test ranking.

A hit now means: the expected path and the expected method. Where an API
genuinely offers two equally-defensible answers, the case lists both — that is
ambiguity in the task, not leniency in the matcher.

Run: python3 tests/test_rank.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "specpack"))
sys.path.insert(0, HERE)

from mcp_server import Index, TOOLS  # noqa: E402
import json as _json  # noqa: E402

# (task, expected path or set of equally-correct paths, method)
GITHUB = [
    ("list issues in a repo", "/repos/{owner}/{repo}/issues", "GET"),
    ("create an issue", "/repos/{owner}/{repo}/issues", "POST"),
    # "get a user" alone is genuinely three-way ambiguous (by id, by username,
    # or the authenticated user), so the case is phrased unambiguously instead of
    # accepting any of three answers — that would hide real ranking errors.
    ("get the authenticated user", "/user", "GET"),
    ("get a user by username", "/users/{username}", "GET"),
    ("list pull requests", "/repos/{owner}/{repo}/pulls", "GET"),
    ("search repositories", "/search/repositories", "GET"),
    ("list commits", "/repos/{owner}/{repo}/commits", "GET"),
    ("create a release", "/repos/{owner}/{repo}/releases", "POST"),
    # deleting a branch is deleting its git ref — there is no /branches DELETE
    ("delete a branch ref", "/repos/{owner}/{repo}/git/refs/{ref}", "DELETE"),
    ("list workflows", "/repos/{owner}/{repo}/actions/workflows", "GET"),
]

STRIPE = [
    ("create a customer", "/v1/customers", "POST"),
    ("create a payment intent", "/v1/payment_intents", "POST"),
    ("list all charges", "/v1/charges", "GET"),
    ("retrieve a subscription", "/v1/subscriptions/{subscription_exposed_id}", "GET"),
    ("create a refund", "/v1/refunds", "POST"),
    ("list invoices", "/v1/invoices", "GET"),
    ("update a product", "/v1/products/{id}", "POST"),
    ("cancel a subscription", "/v1/subscriptions/{subscription_exposed_id}", "DELETE"),
    ("create a checkout session", "/v1/checkout/sessions", "POST"),
    ("list payouts", "/v1/payouts", "GET"),
]


def check(index, cases, label, limit=5):
    fails = []
    for task, want, method in cases:
        wants = {want.rstrip("/")} if isinstance(want, str) else {w.rstrip("/") for w in want}
        rows = index.search(task, limit=limit)["results"]
        rank = next((i for i, r in enumerate(rows, 1)
                     if r["path"].rstrip("/") in wants and r["method"] == method), None)
        # top-1 is the bar for the release gate; top-3 is reported for context
        ok = rank == 1
        if not ok:
            fails.append((task, sorted(wants), method,
                          [(r["method"], r["path"]) for r in rows[:3]], rank))
        print(f"  {'PASS' if ok else 'FAIL'}  {task}"
              + ("" if ok else f"   (rank {rank})"))
    print(f"{label}: {len(cases) - len(fails)}/{len(cases)} exact-endpoint top-1")
    return fails


def main():
    total_fails = []
    # Fixtures come from tests/fixtures.py, which compiles specs/*.json into the
    # scratch cache. They must NOT live in build/ — that is setuptools' staging
    # dir and every release deletes it (cycle 24: this silently disabled the
    # only real ranking check in the gate).
    import fixtures

    for label, cases in [("github", GITHUB), ("stripe", STRIPE)]:
        path = fixtures.index_for(label)
        print(f"\n== {label} ==  (fixture {path})")
        fails = check(Index(path), cases, label)
        for f in fails:
            print(f"     expected {f[1]} {f[2]}, got {f[3]} (rank {f[4]})")
        total_fails.extend(fails)

    # behavioural guards, independent of specs
    print("\n== guards ==")
    idx = Index(fixtures.index_for("github"))
    checks = [
        ("nonsense query returns nothing",
         idx.search("zzzznotathing", limit=5)["results"] == []),
        ("empty query returns nothing", idx.search("", limit=5)["results"] == []),
        ("describe rejects unknown ids", "error" in idx.describe("definitely-not-an-op")),
    ]
    # collection-vs-item must stay distinguishable: the two shapes rank differently
    create = idx.search("create an issue", limit=5)["results"]
    getone = idx.search("get an issue", limit=5)["results"]
    checks.append(("create -> collection endpoint",
                   bool(create) and create[0]["path"].rstrip("/") == "/repos/{owner}/{repo}/issues"))
    checks.append(("retrieve -> item endpoint",
                   bool(getone) and getone[0]["path"].rstrip("/") == "/repos/{owner}/{repo}/issues/{issue_number}"))
    for name, ok in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
        if not ok:
            total_fails.append(name)

    # tools/list must stay tiny regardless of spec size
    size = len(_json.dumps(TOOLS))
    ok = size < 4000
    print(f"  {'PASS' if ok else 'FAIL'}  tools/list is {size} chars, independent of spec size")
    if not ok:
        total_fails.append("tools/list size")

    if total_fails:
        print(f"\n{len(total_fails)} failures")
        return 1
    print("\nall tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

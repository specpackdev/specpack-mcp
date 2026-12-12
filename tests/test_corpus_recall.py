#!/usr/bin/env python3
"""Corpus-wide recall, inside the release gate.

Cycles 21-22 measured this by hand over published apis.guru specs and published
"1/509 resource-word lookups return nothing". Two things made that figure
untrustworthy as a claim:

  * the 509 came from `probe_findability.py`, which walked a cached `corpus_out/`
    and `continue`d over any spec it could not load. One of the 45 cached specs
    was a 0-byte file, so the real corpus was 44 specs and the number was
    quietly computed without it. That is cycle 24's lesson ("a silent skip is a
    defect") found in a probe rather than a test. The spec was refetched this
    cycle; the honest figure over the complete corpus is 1/557 over 680 ops.
  * nothing in the gate ran the sweep at all, so the number could rot exactly
    the way the published 402->408 did.

This test decompresses the shipped fixture (tests/corpus/corpus.json.gz), compiles
every spec with the CURRENT code, and requires the miss set to be *exactly* the
one known stopword fragment. A new miss, a spec that fails to load, or a corpus
that silently shrinks all fail.

Offline: the fixture ships with the package, no network.
"""
import gzip
import json
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from specpack.compile import compile_spec          # noqa: E402
from specpack.mcp_server import Index, handle      # noqa: E402

CORPUS = os.path.join(HERE, "corpus", "corpus.json.gz")

# Measured over the complete 45-spec corpus with the corrected code. The single
# remainder is the word "And" inside adyen's `storeDetailAndSubmitThirdParty` --
# a stopword fragment of a joined segment, not a resource word. Anything else
# appearing here is a regression.
KNOWN_MISSES = {("adyen.com:PayoutService__64", "And", "post-storeDetailAndSubmitThirdParty")}

EXPECTED_SPECS = 45
EXPECTED_OPS = 680
EXPECTED_PROBES = 557

CHECKS = []


def check(name, cond, detail=""):
    CHECKS.append((name, bool(cond), detail))
    print(("PASS  " if cond else "FAIL  ") + name
          + (f"   [{detail}]" if detail and not cond else ""))


def load_corpus():
    with gzip.open(CORPUS, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def resource_words(idx, rec):
    """The words an agent would search for to reach this operation: the last
    non-parameter path segment, camel-split. Base-path words are excluded --
    they are the API's own prefix, not the resource."""
    base = (idx.manifest.get("base_url") or "").rstrip("/")
    u = rec.get("url") or rec.get("p") or ""
    if base and u.startswith(base):
        u = u[len(base):]
    u = u.split("?")[0].split("#")[0]
    segs = [s for s in u.split("/") if s and not s.startswith("{")]
    if not segs:
        return []
    return [w for w in re.findall(r"[A-Z][a-z0-9]*|[a-z0-9]+", segs[-1]) if len(w) >= 3]


def main():
    if not os.path.exists(CORPUS):
        # A missing corpus is a broken test, not a pass: the entire point is
        # that this measurement runs on every release.
        print(f"FATAL: corpus fixture missing at {CORPUS}")
        print("Regenerate with: python3 tools/build_corpus_fixture.py")
        return 1

    corpus = load_corpus()
    check(f"corpus fixture holds {EXPECTED_SPECS} specs", len(corpus) == EXPECTED_SPECS,
          f"found {len(corpus)}")

    tmp = tempfile.mkdtemp(prefix="recall_gate_")
    ops_n = probes = loaded = 0
    missing = set()
    dead_hint_words = []
    first_index = None
    try:
        for name in sorted(corpus):
            spec_file = os.path.join(tmp, "spec.json")
            with open(spec_file, "w", encoding="utf-8") as fh:
                json.dump(corpus[name], fh)
            out = os.path.join(tmp, "idx_" + name.replace("/", "_").replace(":", "_"))
            try:
                compile_spec(spec_file, out)
                idx = Index(out)
            except Exception as e:                      # noqa: BLE001
                check(f"{name} compiles", False, f"{type(e).__name__}: {e}")
                continue
            loaded += 1
            ops_n += len(idx.ops)
            if first_index is None and idx.ops:
                first_index = (name, out)
            for rec in idx.ops:
                for w in resource_words(idx, rec):
                    probes += 1
                    if not idx.search(w, limit=1, _probe=True).get("total_matches"):
                        missing.add((name, w, rec["id"]))
            # the zero-match hint may never advertise a word that resolves to
            # nothing on this very index (cycle 21's second defect)
            hint = idx.search("zzzzqqqqnotaword", limit=1)
            for w in (hint.get("hint") or {}).get("resources") or []:
                if not idx.search(w, limit=1).get("total_matches"):
                    dead_hint_words.append((name, w))

        check("every corpus spec loads and compiles", loaded == len(corpus),
              f"{loaded}/{len(corpus)}")
        check(f"corpus operation count is {EXPECTED_OPS}", ops_n == EXPECTED_OPS, f"got {ops_n}")
        check(f"resource-word probe count is {EXPECTED_PROBES}", probes == EXPECTED_PROBES,
              f"got {probes}")
        check("no hinted word is dead on any corpus spec", not dead_hint_words,
              str(dead_hint_words[:5]))

        new_misses = missing - KNOWN_MISSES
        check("no NEW unfindable resource word across the corpus", not new_misses,
              f"{len(new_misses)} new: {sorted(new_misses)[:5]}")
        check("the known stopword-fragment miss is still the only one",
              missing == KNOWN_MISSES, f"misses={sorted(missing)[:5]}")

        # The recall fix must not have been bought by returning everything: a
        # nonsense word still resolves to nothing, and a real corpus word still
        # resolves through a real JSON-RPC frame.
        if first_index:
            name, out = first_index
            idx = Index(out)
            r = idx.search("zzzzqqqqnotaword", limit=3)
            check("nonsense query returns nothing (recall is not 'return all')",
                  r.get("total_matches") == 0, f"total={r.get('total_matches')}")

            probe_word = None
            for rec in idx.ops:
                ws = resource_words(idx, rec)
                if ws:
                    probe_word = ws[0]
                    break
            if probe_word:
                os.environ["SPECPACK_ALLOW_CALLS"] = "0"
                resp = handle(idx, {"jsonrpc": "2.0", "id": 11, "method": "tools/call",
                                    "params": {"name": "specpack_search",
                                               "arguments": {"query": probe_word}}})
                payload = json.loads(resp["result"]["content"][0]["text"])
                check(f"corpus word {probe_word!r} is findable through JSON-RPC",
                      payload.get("total_matches", 0) >= 1, json.dumps(payload)[:120])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    npass = sum(1 for _n, ok, _d in CHECKS if ok)
    print(f"\n{npass}/{len(CHECKS)} checks passed")
    if npass == len(CHECKS):
        pct = 100.0 * len(missing) / max(probes, 1)
        print(f"CORPUS RECALL VERIFIED: {len(missing)}/{probes} unfindable "
              f"({pct:.2f}%) over {loaded} specs, {ops_n} ops")
        return 0
    print("FAILURES:")
    for n, ok, d in CHECKS:
        if not ok:
            print(f"  - {n}: {d}")
    return 1


if __name__ == "__main__":
    sys.exit(main())

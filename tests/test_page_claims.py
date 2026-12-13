#!/usr/bin/env python3
"""Every test score printed on the page must equal what the suite reports.

Why this exists (cycle 45): the "Accuracy, not just compression" section said

    real tasks on both specs — tests/test_rank.py — 19/19 currently

while the suite reported 20/20 and the SAME page, eleven lines earlier, printed
"20/20 top-1 (10 GitHub + 10 Stripe)". Worse, 19/19 is not a stale-but-harmless
number: the page's own README explains that 19/19 was the score of the LOOSE
matcher that scored "create a refund" as the endpoint that edits one refund, and
that the true exact-endpoint score behind it was 9/19. So the one figure a
reader can independently re-derive was the figure the project had already
published as wrong, sitting in the section that argues about accuracy.

This is the same class as cycles 41-44 (what the reader receives, not the
product) and the same class as cycle 33's stale 1,150x multiplier. The earlier
page-arithmetic test does not catch it: it recomputes multipliers from the two
operands printed next to them, and a test score has no operands on the page --
its operands are in the test file.

So the number is not typed here. It is RUN: the suite is executed, its own
summary lines are parsed, and the page must agree with them. A hand-kept copy of
"20/20" would drift the moment a case is added, which is exactly how 19/19
survived five releases.

Run: python3 tests/test_page_claims.py   (also in release.sh)
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GENESIS = os.path.dirname(os.path.dirname(ROOT))
TEMPLATE = os.path.join(GENESIS, "www", "index.template.html")

FAILS = []


def check(ok, msg):
    print(("  PASS  " if ok else "  FAIL  ") + msg)
    if not ok:
        FAILS.append(msg)
    return ok


def run_suite(script):
    """Execute a test file and sum the 'label: N/M ...' lines it prints.

    Reading the suite's own output rather than importing its case lists means a
    skipped or crashed case lowers the score instead of silently disappearing.
    """
    r = subprocess.run([sys.executable, os.path.join(ROOT, script)],
                       capture_output=True, text=True, timeout=300)
    pairs = re.findall(r":\s*(\d+)/(\d+)\s+exact-endpoint", r.stdout)
    if not r.stdout and r.stderr:
        pairs = re.findall(r":\s*(\d+)/(\d+)\s+exact-endpoint", r.stderr)
    got = sum(int(a) for a, _ in pairs)
    tot = sum(int(b) for _, b in pairs)
    return got, tot, r.returncode, r.stdout


def claims_in(text):
    """{script: [(num,den), ...]} for every 'tests/x.py ... N/M' printed."""
    out = {}
    # the page may wrap the file name in <code>...</code> or bare; allow both
    for m in re.finditer(r"tests/([A-Za-z0-9_]+\.py)[^0-9]{0,120}?(\d+)\s*/\s*(\d+)", text):
        out.setdefault("tests/" + m.group(1), []).append((int(m.group(2)), int(m.group(3))))
    return out


def predicate(text, actual):
    """Problems list. Pure, so the negative control reuses it verbatim.

    actual: {script: (passed, total)}
    """
    problems = []
    claims = claims_in(text)
    if not claims:
        problems.append("page prints no test score at all -- the guard is blind")
    for script, pairs in claims.items():
        if script not in actual:
            problems.append(f"{script}: printed a score but no runner knows the truth")
            continue
        got, tot = actual[script]
        for num, den in pairs:
            if (num, den) != (got, tot):
                problems.append(
                    f"{script}: page prints {num}/{den}, suite reports {got}/{tot}")
    return problems


def main():
    print("page claims vs the suites that back them")

    # Cycle 87: this check needs two maintainer-only inputs — the page template
    # (www/index.template.html, which stage_public_repo.sh never ships) and
    # tests/test_rank.py's fixtures, which compile specs/ (also not shipped; a
    # clone fetches them with ./fetch_wild_specs.sh). Measured in a staged clone:
    # test_rank.py correctly SKIPPED for the missing spec, this check then read
    # an EMPTY suite result as "0/0" against a page saying "20/20" and reported
    # the product as FAILING. Worse, it found the template by walking two
    # directories up out of the clone, so it silently graded a file the reader
    # does not have. Both inputs are maintainer-only: say so, do not blame the
    # reader. Gated on the maintainer marker so this can never mask a real
    # regression where the check IS enforceable.
    if not os.path.exists(os.path.join(ROOT, "release.sh")):
        print("SKIPPED  not a maintainer tree (no release.sh): the page template and "
              "the specs/ fixtures this check compares do not ship to a clone")
        return 3

    text = open(TEMPLATE, encoding="utf-8").read()

    got, tot, rc, out = run_suite("tests/test_rank.py")
    check(rc == 0, f"tests/test_rank.py exits 0 (rc={rc})")
    check(tot > 0, f"parsed a real case count from the suite ({got}/{tot})")
    actual = {"tests/test_rank.py": (got, tot)}

    problems = predicate(text, actual)
    for p in problems:
        print("  FAIL  " + p)
    check(not problems, "every test score on the page equals the suite's own report")

    # Cross-check: the page must not contradict itself. It states the score
    # twice (lede + Accuracy section); both must be the same pair.
    pairs = claims_in(text).get("tests/test_rank.py", [])
    check(len(set(pairs)) <= 1,
          f"the page states one rank score, not several: {sorted(set(pairs))}")

    # Negative control: the real published defect must be rejected by the SAME
    # predicate -- the page as shipped in cycle 44 said 19/19.
    mutant = text.replace(f"{got}/{tot} currently", "19/19 currently")
    caught = predicate(mutant, actual)
    check(bool(caught), f"control: 19/19 on the page is rejected ({len(caught)} problems)")
    if caught:
        print("        " + caught[0])

    # Second control: a suite that loses a case must move the claim, i.e. the
    # number is derived, not accepted. Simulate one fewer passing case.
    caught2 = predicate(text, {"tests/test_rank.py": (got - 1, tot)})
    check(bool(caught2), "control: a suite that drops a case makes the page wrong")

    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)}")
        return 1
    print("PAGE CLAIMS MATCH THEIR SUITES")
    return 0


if __name__ == "__main__":
    sys.exit(main())

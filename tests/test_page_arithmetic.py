"""Every ratio printed on the page must equal the numbers the page itself prints.

Cycle 18 fixed a published token count that had been wrong for five cycles by
putting a *ceiling* on the fixed surface. A ceiling bounds growth; it does not
tie the page to arithmetic. So the lede went on saying "1,150x less context"
long after the surface it divides by changed from 402 to 408 tokens, and any
reader could disprove it by dividing two numbers shown further down the page.

This test recomputes each published ratio from the operands displayed next to
it and fails when the arithmetic does not hold. It is deliberately a
derivation, not a list of expected strings: a list would have to be updated by
hand at the same moment the bug is introduced.

Run: python3 -m pytest tests/test_page_arithmetic.py  (also in release.sh)
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "..", "..", "www", "index.template.html")

# claimed multiplier -> (numerator label, numerator, denominator label, denominator)
# Each pair of operands MUST appear on the page; the claim is then re-derived.
RATIOS = [
    ("less context", "462,486", 462486, "417", 417),
    ("cheaper than grepping", "15,092", 15092, "2,953", 2953),
    ("vs 1294-tool server", "2,312,430", 2312430, "2,953", 2953),
    ("stripe vs grep", "46,768", 46768, "3,205", 3205),
    ("stripe vs jq", "50,866", 50866, "3,205", 3205),
]

FAILS = []


def check(ok, msg):
    print(("  PASS  " if ok else "  FAIL  ") + msg)
    if not ok:
        FAILS.append(msg)
    return ok


def ratios_in(text):
    """Every 'N.Nx' / 'N,NNNx' multiplier the page prints, as floats."""
    out = []
    for m in re.finditer(r"([\d,]+(?:\.\d+)?)\s*×", text):
        raw = m.group(1).replace(",", "")
        try:
            out.append(float(raw))
        except ValueError:
            pass
    return out


def predicate(text, ratios=RATIOS):
    """Returns list of problems. Text-only, so the control can reuse it."""
    problems = []
    printed = ratios_in(text)
    if not printed:
        problems.append("no multiplier found on the page at all")
    for label, num_s, num, den_s, den in ratios:
        if num_s not in text or den_s not in text:
            problems.append(f"{label}: operand missing ({num_s} / {den_s})")
            continue
        want = round(num / den, 1)
        # A published multiplier may be the floor or the nearest round of the
        # true ratio -- both understate or match, neither invents a win. What is
        # NOT allowed is a number that cannot be reached by rounding at all
        # (1,150 vs 1,133.5 = the stale-surface bug this test exists for).
        acceptable = {float(int(want)), float(int(want) + 1), round(want, 1)}
        ok = any(abs(p - want) <= 0.6 and p in acceptable for p in printed)
        if not ok:
            closest = min(printed, key=lambda p: abs(p - want)) if printed else None
            problems.append(
                f"{label}: page implies {closest}× but {num_s}/{den_s} = {want}×")
    return problems


def main():
    print("page arithmetic")
    text = open(TEMPLATE, encoding="utf-8").read()

    problems = predicate(text)
    for p in problems:
        print("  FAIL  " + p)
    check(not problems, f"all {len(RATIOS)} published ratios derive from the page's own operands")

    check("1,150" not in text and "1150" not in text,
          "the stale 402-token ratio (1,150x) is gone")

    # Negative control: the exact historical defect must be caught by the SAME
    # predicate, not by a second hand-written copy of the rules.
    mutant = text.replace("1,109", "1,150")
    caught = predicate(mutant)
    check(bool(caught), f"control: predicate rejects the 1,150x mutant ({len(caught)} problems)")
    if caught:
        print("        " + caught[0])

    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)}")
        return 1
    print("PAGE ARITHMETIC VERIFIED")
    return 0


if __name__ == "__main__":
    sys.exit(main())

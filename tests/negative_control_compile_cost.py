#!/usr/bin/env python3
"""Negative control: the compile-cost guard must go RED when the row goes stale.

Cycle 50 added tests/test_compile_cost.py. An assertion is worth nothing until
it has been seen to fail, and this project has caught its own checker lying five
times (24, 34, 35, 43, 46) -- including a control that passed on deliberately
broken code because it imported the wrong tree.

This control does NOT touch the real README or page. It mutates a COPY of the
text in memory and requires the test's own parsers and decision function to
report the defect for each of the ways this row can rot:

  1. the page and README drift apart            (cycle 45's class)
  2. the published figure goes stale, e.g. the
     page still says 110 MB after a regression   (cycle 33's class)
  3. the row disappears from one of them       (silent removal, cycle 24's class)
  4. an incumbent-class OOM (2.1 GB) is measured against a 110 MB claim
  5. a 2.1 GB figure is PUBLISHED as our result -- caught even if the box agrees

Every case must be reported; if any case is not, this control fails loudly
instead of quietly passing.

Run: python3 tests/negative_control_compile_cost.py
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST = os.path.join(ROOT, "tests", "test_compile_cost.py")

spec = importlib.util.spec_from_file_location("tcc", TEST)
tcc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tcc)  # functions only; main() is guarded

with open(tcc.README, encoding="utf-8") as fh:
    readme_text = fh.read()
with open(tcc.TEMPLATE, encoding="utf-8") as fh:
    page_text = fh.read()

FAILS = []


def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + (("  [%s]" % detail) if detail else ""))
    if not ok:
        FAILS.append(name)


MEASURED_OK = {"rc": 0, "wall_s": 0.362, "peak_mb": 110.5, "ops": 1294}
MEASURED_OOM = {"rc": 0, "wall_s": 61.0, "peak_mb": 2120.0, "ops": 1294}

# 1. sanity first: the unmutated text must parse, or every case below is vacuous.
#    (Cycle 34: a test of absence must first prove presence.)
base_readme = tcc.parse_readme(readme_text)
base_page = tcc.parse_page(page_text)
check("baseline: README parses both rows", base_readme.get("github") and base_readme.get("stripe"),
      repr(base_readme))
check("baseline: page parses both rows", base_page.get("github") and base_page.get("stripe"),
      repr(base_page))
check("baseline: a healthy measurement is accepted",
      not tcc.judge("github", MEASURED_OK, base_readme["github"]))

# 2. drift: page says 110 MB, README says 120 MB -> the pair check must see it
drifted_readme = readme_text.replace("0.33 s, 110 MB", "0.33 s, 120 MB")
r2 = tcc.parse_readme(drifted_readme)
check("caught: README/page drift (110 vs 120 MB)",
      r2.get("github") != base_page.get("github"), "%r vs %r" % (r2.get("github"), base_page.get("github")))

# 3. staleness: the page keeps an old number after a regression -> judge() red
stale = tcc.parse_page(page_text.replace("0.33 s · 110 MB", "0.33 s · 60 MB"))
problems = tcc.judge("github", MEASURED_OK, stale["github"])
check("caught: page claims 60 MB, box measures 110.5 MB", bool(problems), "; ".join(problems))

# 4. removal: the row disappears -> the parser must return nothing for it
removed = tcc.parse_page(page_text.replace(
    '<tr><td>compile Stripe spec</td><td class="num bad">OOM at 2.1 GB</td>'
    '<td class="num good">0.18 s · 52 MB</td></tr>', ""))
check("caught: page row removed", "stripe" not in removed, repr(removed))

# 5. an incumbent-class OOM measured now must be red against a 110 MB claim
problems = tcc.judge("github", MEASURED_OOM, base_readme["github"])
check("caught: 2.1 GB peak measured against the 110 MB claim", bool(problems), "; ".join(problems))

# 6. publishing the incumbent's OOM as OUR result must be red even if the box agrees
lie = (0.33, 2120)
problems = tcc.judge("github", {"rc": 0, "wall_s": 0.33, "peak_mb": 2120.0, "ops": 1294}, lie)
check("caught: a 2.1 GB figure published as ours", bool(problems), "; ".join(problems))

# 7. a wall-time blow-up (complexity regression) must be red
problems = tcc.judge("github", {"rc": 0, "wall_s": 40.0, "peak_mb": 110.5, "ops": 1294},
                     base_readme["github"])
check("caught: 40 s compile against a 0.33 s claim", bool(problems), "; ".join(problems))

print()
if FAILS:
    print("NEGATIVE CONTROL BROKEN: %d case(s) did not go red" % len(FAILS))
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("NEGATIVE CONTROL: all 7 cases go red; the compile-cost guard can fail")

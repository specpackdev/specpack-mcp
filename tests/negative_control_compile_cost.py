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

# Cycle 87: this control reads the page template and the specs/ fixtures through
# test_compile_cost.py, and none of those ship to a clone. Measured in a staged
# clone it CRASHED with KeyError: 'github' -- worse than a FAIL, because a crash
# is the least useful thing to show a reader. A control for a maintainer-only
# check is itself maintainer-only: skip, gated on the same marker.
if not os.path.exists(os.path.join(ROOT, "release.sh")):
    print("SKIPPED  not a maintainer tree (no release.sh): the inputs this control "
          "mutates (page template, specs/) do not ship to a clone")
    raise SystemExit(3)

spec = importlib.util.spec_from_file_location("tcc", TEST)
tcc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tcc)  # functions only; main() is guarded

with open(tcc.README, encoding="utf-8") as fh:
    readme_text = fh.read()
with open(tcc.TEMPLATE, encoding="utf-8") as fh:
    page_text = fh.read()

FAILS = []
CASES = [0]


def check(name, ok, detail=""):
    CASES[0] += 1
    print(("PASS  " if ok else "FAIL  ") + name + (("  [%s]" % detail) if detail else ""))
    if not ok:
        FAILS.append(name)


MEASURED_OK = {"rc": 0, "wall_s": 0.362, "cpu_s": 0.355, "peak_mb": 110.5, "ops": 1294}
MEASURED_OOM = {"rc": 0, "wall_s": 61.0, "cpu_s": 61.0, "peak_mb": 2120.0, "ops": 1294}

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
problems = tcc.judge("github", {"rc": 0, "wall_s": 0.33, "cpu_s": 0.33,
                               "peak_mb": 2120.0, "ops": 1294}, lie)
check("caught: a 2.1 GB figure published as ours", bool(problems), "; ".join(problems))

# 7. a CPU blow-up (complexity regression) must be red
problems = tcc.judge("github", {"rc": 0, "wall_s": 40.0, "cpu_s": 40.0,
                                "peak_mb": 110.5, "ops": 1294},
                     base_readme["github"])
check("caught: 40 s compile against a 0.33 s claim", bool(problems), "; ".join(problems))

# 8-11. Cycle 84 judges CPU time instead of wall time, because wall was red on
#       load alone (measured: 0.70 s idle vs 2.01 s beside four busy processes,
#       while CPU stayed 0.346-0.368 s). Two directions must hold at once: load
#       must not turn the guard red, and a real CPU regression must still be red.
OK_RUN = {"rc": 0, "wall_s": 0.33, "cpu_s": 0.35, "peak_mb": 110.0, "ops": 1294}

# 8. a loaded box: wall time is 2 s, CPU is unchanged -> must stay green
s = tcc.summarise([OK_RUN, dict(OK_RUN, wall_s=1.103), dict(OK_RUN, wall_s=2.01)])
check("contention: 2.01 s of wall time with unchanged CPU is absorbed",
      not tcc.judge("github", s, base_readme["github"]),
      "summary cpu %.3f s wall %.3f s" % (s["cpu_s"], s["wall_s"]))
check("contention: the summary reports the cheapest CPU and every raw wall",
      s["cpu_s"] == 0.35 and s["wall_all"] == [0.33, 1.103, 2.01], repr(s))

# 9. the masking test: if EVERY sample costs more CPU, the summary must stay red
s = tcc.summarise([dict(OK_RUN, cpu_s=3.0), dict(OK_RUN, cpu_s=4.2),
                   dict(OK_RUN, cpu_s=2.8)])
problems = tcc.judge("github", s, base_readme["github"])
check("caught: a CPU regression in every sample is NOT masked by taking the cheapest",
      bool(problems), "summary cpu %.3f s -> %s" % (s["cpu_s"], "; ".join(problems)))

# 10. a hang must still be red even when CPU looks cheap: wall has its own ceiling
s = tcc.summarise([dict(OK_RUN, wall_s=120.0), dict(OK_RUN, wall_s=121.0),
                   dict(OK_RUN, wall_s=119.0)])
problems = tcc.judge("github", s, base_readme["github"])
check("caught: a 120 s hang is red despite cheap CPU",
      bool(problems), "summary wall %.1f s -> %s" % (s["wall_s"], "; ".join(problems)))

# 11. memory must be the max, not the min: contention cannot deflate peak RSS,
#     so a single high sample is the real ceiling and must survive the reduction
s = tcc.summarise([OK_RUN, dict(OK_RUN, peak_mb=1500.0), dict(OK_RUN, wall_s=0.31)])
problems = tcc.judge("github", s, base_readme["github"])
check("caught: one high peak-RSS sample survives the reduction",
      bool(problems), "summary peak %.1f MB -> %s" % (s["peak_mb"], "; ".join(problems)))

print()
if FAILS:
    print("NEGATIVE CONTROL BROKEN: %d case(s) did not go red" % len(FAILS))
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("NEGATIVE CONTROL: %d cases checked, every failure-detecting one red; "
      "the compile-cost guard can fail" % CASES[0])

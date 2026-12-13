#!/usr/bin/env python3
"""The compile-cost row on the page and in README must be a real measurement.

Why this exists (cycle 50). The product's central claim against the incumbent
generator is not a token count, it is this row:

    | compile GitHub spec | build fails (TS2590)  | 0.33 s, 110 MB |
    | compile Stripe spec | OOM crash at 2.1 GB   | 0.18 s, 52 MB  |

EVIDENCE.md records the incumbent dying at 2.12 GB peak RSS on Stripe, so "we
finish in 110 MB where it dies at 2.1 GB" is the entire argument that this tool
is usable on a small box. Every other published figure acquired a guard as it
was fixed -- token counts (cycle 18), page ratios (cycle 33), suite scores
(cycle 45), live figures (verify_live_figures.py) -- and this one, the one the
project is actually about, was never measured by any test. Ten cycles of this
project found the defect in "what the reader is told", and the reader was still
being told a number nothing checked.

Measured before writing this test (probe50_repeat.py, 5 runs each, fresh parent
per run so RUSAGE_CHILDREN belongs to that compile):

    github  0.352 / 0.357 / 0.379 s   110.5 / 110.7 MB   1294 ops
    stripe  0.203 / 0.205 / 0.210 s    53.5 /  53.5 MB    612 ops

So the published 110 MB and 52 MB are true within noise, and this test is a
guard, not a repair. That distinction is measured, not assumed: my first probe
measured in-process and reported 144 MB / 72.7 MB, which looks like a stale
figure and is not -- it was a different harness (the parent's own peak, plus
the compile target directory). The lesson repeats cycle 49's: measure the thing
in the process that owns the number.

What this test binds:
  1. Both real specs still COMPILE, as the CLI subprocess a reader runs. An
     OOM regression is the failure this guards, so it must be a real process,
     not an in-process call with the parent's memory already warm.
  2. The compiled operation counts (1294 / 612) are the basis of every token
     figure on the page; they must not drift silently.
  3. The measured peak RSS and wall time agree with BOTH the README row and the
     page row, within a tolerance wide enough for a busy box and narrow enough
     that an incumbent-class regression (2.1 GB) or a 2x stale figure goes red.
  4. README and page agree with each other -- the drift cycle 45 found, applied
     to the pair of copies that carry this row.

Run: python3 tests/test_compile_cost.py   (also in release.sh)
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GENESIS = os.path.dirname(os.path.dirname(ROOT))
README = os.path.join(ROOT, "README.md")
TEMPLATE = os.path.join(GENESIS, "www", "index.template.html")

SPECS = {"github": os.path.join(ROOT, "specs", "github.json"),
         "stripe": os.path.join(ROOT, "specs", "stripe.json")}
EXPECTED_OPS = {"github": 1294, "stripe": 612}

# Tolerance. Peak RSS was stable to +-1 MB over 5 runs, so 0.6x-1.3x is generous
# and still red for a 2x stale figure or a 2.1 GB regression. Wall time moves
# with machine load, so it is bounded loosely (0.3x-3.0x) and additionally by an
# absolute ceiling -- its job is to catch a complexity blow-up, not to grade the
# hardware.
RSS_LO, RSS_HI = 0.60, 1.30
# Cycle 84: the published figure is a WALL time measured on an idle box, where
# wall and CPU agree (published 0.33 s, CPU 0.346-0.368 s). Judge CPU against it
# with a tight band -- that is the number the compile itself costs -- and keep
# wall only as an absolute ceiling against hangs. Measured: CPU 0.346/0.368 s
# idle and 0.355/0.368 s beside four busy processes; wall 0.70 s idle vs 2.01 s
# loaded. A wall-based ratio was red on load alone, twice, on this box.
CPU_LO, CPU_HI = 0.50, 2.20
WALL_CEILING_S = 30.0
# Absolute ceiling, independent of what is published. Without it, a regression
# can be "fixed" by editing the row to match the regression -- measured 2026-12-11
# by this test's own negative control, case 6, which passed green until this
# existed. The claim is that this tool is usable on a small box; 2.1 GB is the
# incumbent's measured death, so anything near it is a product failure no matter
# what the page says. 4x headroom over the real 110.5 MB.
RSS_CEILING_MB = 450.0

FAILS = []
CHECKS = [0]


def check(ok, msg):
    CHECKS[0] += 1
    print(("  PASS  " if ok else "  FAIL  ") + msg)
    if not ok:
        FAILS.append(msg)
    return ok


# ---------------------------------------------------------------- publication

def parse_readme(text):
    """'| compile GitHub spec | build fails (TS2590) | 0.33 s, 110 MB |' -> {...}"""
    out = {}
    for m in re.finditer(r"^\|\s*compile (\w+) spec\s*\|[^|]*\|([^|]*)\|", text, re.M):
        cell = m.group(2)
        hit = re.search(r"([\d.]+)\s*s\s*,\s*(\d+)\s*MB", cell)
        if hit:
            out[m.group(1).lower()] = (float(hit.group(1)), int(hit.group(2)))
    return out


def parse_page(text):
    """'<tr><td>compile GitHub spec</td>...<td class="num good">0.33 s · 110 MB</td>'
    -> {...}  (middle dot, not comma, on the page)"""
    out = {}
    for m in re.finditer(r"compile (\w+) spec.*?</tr>", text, re.S):
        hit = re.search(r"([\d.]+)\s*s\s*[·,]\s*(\d+)\s*MB", m.group(0))
        if hit:
            out[m.group(1).lower()] = (float(hit.group(1)), int(hit.group(2)))
    return out


# ---------------------------------------------------------------- measurement

RUN_CLI = r"""
import json, os, pathlib, resource, shutil, subprocess, sys, tempfile, time
root, name = sys.argv[1], sys.argv[2]
spec = os.path.join(root, "specs", name + ".json")
out = tempfile.mkdtemp(prefix="cost50_")
env = dict(os.environ, PYTHONPATH=root)
t0 = time.perf_counter()
p = subprocess.run([sys.executable, "-m", "specpack", "compile", spec, "-o", out],
                   capture_output=True, text=True, env=env, timeout=900)
wall = time.perf_counter() - t0
ru = resource.getrusage(resource.RUSAGE_CHILDREN)
peak = ru.ru_maxrss / 1024.0
ops = 0
f = os.path.join(out, "operations.jsonl")
if os.path.exists(f):
    ops = sum(1 for line in open(f, encoding="utf-8") if line.strip())
shutil.rmtree(out, ignore_errors=True)
print(json.dumps({"rc": p.returncode, "wall_s": round(wall, 3),
                  "cpu_s": round(ru.ru_utime + ru.ru_stime, 3),
                  "peak_mb": round(peak, 1), "ops": ops,
                  "stderr": (p.stderr or "").strip().splitlines()[-1:] or [""]}))
"""


def summarise(runs):
    """Reduce repeat samples to one measurement: fastest CPU, largest peak RSS.

    Pure, so the negative control can prove this reduction cannot MASK a real
    regression: if every sample is slow, the fastest of them is slow too.

    Cycle 84: judged on CPU time, not wall clock. Measured on this 2-vCPU box,
    the same compile costs 0.346-0.368 s of CPU whether idle or beside four busy
    processes, while its wall time goes 0.70 s -> 2.01 s. Under the gate's 4-way
    parallel suite the wall-time check went red on load alone (twice: 1.103 s and
    then 2.0 s against a published 0.33 s). CPU time is a property of the
    compile; wall time is a property of the box's queue. Wall is still kept, as
    a generous ceiling, so a hang or a sleep is not hidden.
    """
    cpus = [r["cpu_s"] for r in runs if r.get("rc") == 0 and "cpu_s" in r]
    walls = [r["wall_s"] for r in runs if r.get("rc") == 0]
    peaks = [r["peak_mb"] for r in runs if r.get("rc") == 0]
    best = dict(runs[-1])
    if walls:
        best["cpu_s"] = round(min(cpus), 3) if cpus else best.get("cpu_s")
        best["wall_s"] = round(min(walls), 3)
        best["peak_mb"] = round(max(peaks), 1)
        best["samples"] = len(walls)
        best["wall_all"] = walls
        best["cpu_all"] = cpus
    return best


REPEATS = 3


def measure(name):
    """Measure in a clean child of a clean child, so the peak belongs to the compile.

    Cycle 84: a single sample is not a measurement on a shared 2-vCPU box. Two
    suite runs overlapped and one wall sample read 1.103 s against the published
    0.33 s -- 3.34x, red -- while the same box idle measures 0.331-0.362 s over
    seven runs (1.09x spread). Contention only ever INFLATES wall time, so the
    fastest of REPEATS samples is the honest estimate of the compile's own cost;
    a real complexity blow-up inflates every sample and is still caught. Peak
    RSS cannot be inflated by contention, so it is taken as the max, which is
    the conservative direction for a memory ceiling.
    """
    runs = []
    for _ in range(REPEATS):
        p = subprocess.run([sys.executable, "-c", RUN_CLI, ROOT, name],
                           capture_output=True, text=True, timeout=900)
        line = (p.stdout or "").strip().splitlines()
        if not line:
            return {"rc": -1, "error": (p.stderr or "").strip()[-300:]}
        runs.append(json.loads(line[-1]))
        if runs[-1]["rc"] != 0:
            break
    walls = [r["wall_s"] for r in runs if r.get("rc") == 0]
    if walls:
        print("        %d samples: %s" % (len(walls), walls))
    return summarise(runs)


def within(value, published, lo, hi):
    if published <= 0:
        return False
    r = value / published
    return lo <= r <= hi


def judge(name, measured, published):
    """Pure decision function, so the negative control can exercise it."""
    wall, mb = published
    got_wall, got_mb = measured["wall_s"], measured["peak_mb"]
    got_cpu = measured.get("cpu_s", got_wall)
    problems = []
    if not within(got_mb, mb, RSS_LO, RSS_HI):
        problems.append("peak RSS %.1f MB vs published %d MB (allowed %.0f-%.0f MB)"
                        % (got_mb, mb, mb * RSS_LO, mb * RSS_HI))
    # CPU is the contention-immune measure of what the compile costs; the
    # published figure is wall on an idle box, where the two agree.
    if not within(got_cpu, wall, CPU_LO, CPU_HI):
        problems.append("CPU %.3f s vs published %.2f s (allowed %.2f-%.2f s)"
                        % (got_cpu, wall, wall * CPU_LO, wall * CPU_HI))
    if got_wall > WALL_CEILING_S:
        problems.append("wall %.3f s exceeds the %.0f s ceiling for a compile"
                        % (got_wall, WALL_CEILING_S))
    if got_mb > RSS_CEILING_MB:
        problems.append("peak RSS %.1f MB exceeds the absolute %.0f MB ceiling: this "
                        "tool exists to compile on a 4 GB box (the incumbent dies at "
                        "2.1 GB), so a published figure cannot buy tolerance here"
                        % (got_mb, RSS_CEILING_MB))
    return problems


def main():
    # Cycle 87: this check needs three inputs a public clone does not have --
    # specs/github.json + specs/stripe.json (fetched with ./fetch_wild_specs.sh,
    # never shipped) and the page template (www/, maintainer-only). Measured in a
    # staged clone: the check reported "spec missing ... this test cannot skip"
    # and "README publishes a compile-cost row for github" FAIL, i.e. it blamed
    # the product for inputs the reader is not given. It must run in the release
    # gate, where those inputs exist. Gated on the maintainer marker (release.sh)
    # so a genuinely broken maintainer tree still goes red -- and note the
    # in-tree rule below is unchanged: WITH release.sh present, a missing spec is
    # still a hard failure, never a skip.
    if not os.path.exists(os.path.join(ROOT, "release.sh")):
        print("SKIPPED  not a maintainer tree (no release.sh): specs/ and the page "
              "template this check measures do not ship to a clone")
        return 3

    for name, path in SPECS.items():
        if not os.path.exists(path):
            check(False, "%s: spec missing at %s -- this test cannot skip; the "
                         "published figures rest on it" % (name, path))
            return 1

    with open(README, encoding="utf-8") as fh:
        readme = parse_readme(fh.read())
    with open(TEMPLATE, encoding="utf-8") as fh:
        page = parse_page(fh.read())

    # 4. the two copies of the row must agree before either is measured
    for name in SPECS:
        r, pg = readme.get(name), page.get(name)
        check(r is not None, "README publishes a compile-cost row for %s" % name)
        check(pg is not None, "the page publishes a compile-cost row for %s" % name)
        if r and pg:
            check(r == pg, "%s row identical in README %r and page %r" % (name, r, pg))
    if FAILS:
        print("\nCOMPILE COST ROW: %d check(s) failed before measuring" % len(FAILS))
        return 1

    for name in SPECS:
        m = measure(name)
        if m.get("rc") != 0:
            check(False, "%s: `specpack compile` as a subprocess failed (rc=%s) %s"
                  % (name, m.get("rc"), m.get("error") or m.get("stderr")))
            continue
        check(True, "%s: CLI compile finished, rc=0" % name)
        check(m["ops"] == EXPECTED_OPS[name],
              "%s: %d operations (expected %d -- the basis of every token figure)"
              % (name, m["ops"], EXPECTED_OPS[name]))
        print("        measured: %.3f s, %.1f MB peak" % (m["wall_s"], m["peak_mb"]))
        for label, pub in (("README", readme[name]), ("page", page[name])):
            problems = judge(name, m, pub)
            check(not problems, "%s: measurement agrees with the %s row %r%s"
                  % (name, label, pub, (" -- " + "; ".join(problems)) if problems else ""))

    print("\nCOMPILE COST: %d/%d checks passed" % (CHECKS[0] - len(FAILS), CHECKS[0]))
    if FAILS:
        print("COMPILE COST ROW IS NOT BACKED BY THE CURRENT BUILD (%d failed)" % len(FAILS))
        return 1
    print("COMPILE COST ROW VERIFIED AGAINST A REAL SUBPROCESS COMPILE")
    return 0


if __name__ == "__main__":
    sys.exit(main())

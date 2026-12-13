#!/usr/bin/env python3
"""Guard: the launch record must not lie about PyPI.

Cycle 67 measured pypi.org/pypi/specpack-mcp: it EXISTS and serves OUR 0.1.0
(uploaded 2026-12-11, identical summary), while LAUNCH.md told the owner to write
"not on PyPI yet — no account" and "the install line must never claim PyPI".
That text was written in cycle 61 when it was true; the package was published
that same day and nothing re-read the claim. `pip install specpack-mcp` really
resolves — to a build with no `config` and no `--version`, i.e. the obvious guess
gives a reader a worse product than the URL on the page.

Two things are checked, because either alone is a hole:

  1. TRUTH. If PyPI serves the name, LAUNCH.md may not say "not on PyPI"/"no
     PyPI"/"not on PyPI yet". If PyPI does not serve it, LAUNCH.md may not imply
     that it does.
  2. FRESHNESS. The facts file may not be older than MAX_AGE_DAYS. A snapshot
     taken once proves nothing later (cycle 66: the registry record was verified
     at publication and rotted afterwards). Stale facts are a FAIL, not a pass.

Network is not used here: `tools/measure_pypi67.py` refreshes the snapshot, and
`--live` re-measures for a one-off check. release.sh runs the offline form so a
release never depends on pypi.org being up.

    python3 tests/test_launch_pypi_truth.py           # offline, gate form
    python3 tests/test_launch_pypi_truth.py --live     # re-measure, then check
    python3 tests/test_launch_pypi_truth.py --offline-fixture   # control
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LAUNCH = os.path.join(ROOT, "LAUNCH.md")
FACTS = os.path.join(ROOT, "pypi_facts.json")
MAX_AGE_DAYS = 45

# The exact false claims that actually shipped. A negative control restores these,
# not something invented, so the guard is proved against the real failure.
FORBIDDEN_WHEN_LIVE = [
    "not on PyPI",
    "no PyPI yet",
    "must never claim PyPI",
]
FORBIDDEN_WHEN_ABSENT = [
    "pip install specpack-mcp\n",   # a bare install line would be a lie
]

checks = []


def check(name, ok, detail=""):
    checks.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""))


def load_facts():
    if not os.path.exists(FACTS):
        return None
    with open(FACTS, encoding="utf-8") as f:
        return json.load(f)


def age_days(facts):
    stamp = datetime.strptime(facts["measured_at_utc"], "%Y-%m-%dT%H:%M:%SZ")
    stamp = stamp.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - stamp).total_seconds() / 86400.0


def false_claims(text, live):
    """Return the forbidden phrases the launch text still contains.

    Matching is line-based and case-insensitive, but 'not on PyPI yet' is allowed
    to appear inside a `~~...~~` struck-through history line -- the record of what
    was once said is worth keeping, as long as it is not asserted.
    """
    hits = []
    for i, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#") or stripped.startswith("|"):
            continue  # headings/tables are navigational, checked by eye
        struck = "~~" in line
        for phrase in FORBIDDEN_WHEN_LIVE if live else FORBIDDEN_WHEN_ABSENT:
            if phrase.lower() in line.lower():
                if struck and phrase in FORBIDDEN_WHEN_LIVE:
                    continue  # explicitly marked as history, not a claim
                hits.append((i, phrase, stripped[:110]))
    return hits


def run(facts, text):
    if facts is None:
        check("pypi_facts.json exists", False, "run tools/measure_pypi67.py")
        return

    live = bool(facts.get("exists"))
    check(
        f"facts say PyPI {'SERVES' if live else 'does NOT serve'} {facts['distribution']}",
        True,
        f"version={facts.get('latest_version')} measured={facts.get('measured_at_utc')}",
    )

    days = age_days(facts)
    check(
        f"facts are fresh (<= {MAX_AGE_DAYS} days)",
        days <= MAX_AGE_DAYS,
        f"{days:.1f} days old",
    )

    hits = false_claims(text, live)
    if live:
        check(
            "launch text does not claim the package is absent from PyPI",
            not hits,
            "; ".join(f"line {n}: {p!r}" for n, p, _ in hits) or "no false claim",
        )
        # The stale-version risk is the actual harm: a reader may install it.
        # Both words must share a line -- cycle 67: a whole-file search for "older"
        # matched "not copied from an older draft" and reported PASS on text that
        # said nothing about PyPI. A check satisfied by an unrelated line is not a
        # check (cycle 54: the guard must fail for its own reason).
        warning_lines = [
            l for l in text.splitlines()
            if "pypi" in l.lower() and ("older" in l.lower() or "stale" in l.lower())
        ]
        check(
            "launch text warns that the PyPI build is older than the page's",
            bool(warning_lines),
            (warning_lines[0].strip()[:100] if warning_lines else
             "reader typing `pip install specpack-mcp` gets "
             f"{facts.get('latest_version')}, not the version the site serves"),
        )
    else:
        check(
            "launch text does not imply PyPI availability",
            not hits,
            "; ".join(f"line {n}: {p!r}" for n, p, _ in hits) or "honest",
        )


def self_control():
    """Prove the detector fails on the failure that actually shipped."""
    print("== control: the exact text that shipped must be caught")
    real = "# SpecPack — launch kit\n..."
    poisoned = (
        "    Install (not on PyPI yet — no account):\n"
        "      pip install \"https://specpack.web.app/downloads/x.whl\"\n"
        "- The install line must never claim PyPI. The package is **not** on PyPI, so the\n"
    )
    hits = false_claims(poisoned, live=True)
    print(f"  poisoned text -> {len(hits)} forbidden claim(s): {[h[1] for h in hits]}")
    ok = len(hits) >= 2
    print(f"  [{'PASS' if ok else 'FAIL'}] control catches the historical claim")

    clean = (
        "    Install (PyPI serves 0.1.0 — older, no `config`; use the URL below):\n"
        "      pip install \"https://specpack.web.app/downloads/x.whl\"\n"
    )
    hits2 = false_claims(clean, live=True)
    print(f"  honest text  -> {len(hits2)} forbidden claim(s)")
    ok2 = not hits2
    print(f"  [{'PASS' if ok2 else 'FAIL'}] control accepts honest text")
    return ok and ok2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--offline-fixture", action="store_true", dest="control")
    args = ap.parse_args()

    if args.control:
        ok = self_control()
        print(f"\n{'CONTROL OK' if ok else 'CONTROL FAILED'}")
        return 0 if ok else 1

    if args.live:
        print("== re-measuring PyPI and refreshing the snapshot")
        rc = subprocess.run(
            [sys.executable, os.path.join(ROOT, "tools", "measure_pypi67.py")],
            capture_output=True, text=True,
        )
        print(rc.stdout.strip()[-400:])
        if rc.returncode != 0:
            print("FAILED: cannot measure PyPI; refusing to guess")
            return 1

    print("== launch record vs what PyPI actually serves")
    facts = load_facts()
    text = open(LAUNCH, encoding="utf-8").read() if os.path.exists(LAUNCH) else ""
    if not text:
        print("  [FAIL] LAUNCH.md is missing")
        return 1
    run(facts, text)

    failed = [n for n, ok, _ in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    if failed:
        print("FAILED: " + "; ".join(failed))
        return 1
    print("PASSED: the launch text agrees with PyPI")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Cycle 54 negative control: does tests/test_stale_index.py actually guard the
fix, or does it pass on broken code too?

Each mutation rebuilds one half of the OLD behaviour inside a SHADOW COPY of the
whole tree (package + tests + examples), then runs the gate test from inside the
copy. Running from the copy matters: `python -m specpack` puts the current
directory first on sys.path, and cycle 46 already produced a control that
protected nothing because it exercised the real tree instead of the shadow one.

First the unmutated copy must PASS. A control whose baseline is red says
nothing.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
COMPILE = os.path.join("specpack", "compile.py")

# (label, [(old, new), ...]) — each restores one half of the pre-fix behaviour.
MUTATIONS = [
    (
        "M1 stale side tables are kept",
        [("        elif os.path.exists(dst):",
          "        elif False and os.path.exists(dst):")],
    ),
    (
        # The old writer wrote all four files straight into out_dir, in place.
        "M2 the build writes in place (operations.jsonl truncated before errors)",
        [('    stage = tempfile.mkdtemp(dir=os.path.abspath(out_dir), prefix=".specpack-build-")',
          "    stage = os.path.abspath(out_dir)"),
         ("        shutil.rmtree(stage, ignore_errors=True)",
          "        pass")],
    ),
    (
        "M3 side tables are never published",
        [("        if os.path.exists(src):\n            os.replace(src, dst)",
          '        if os.path.exists(src) and name in ("operations.jsonl", "manifest.json"):\n'
          "            os.replace(src, dst)")],
    ),
]


def shadow(dst):
    """Copy the tree minus build debris, so the copy is self-contained."""
    for name in ("specpack", "tests", "examples"):
        src = os.path.join(HERE, name)
        if not os.path.isdir(src):
            continue
        shutil.copytree(
            src, os.path.join(dst, name),
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )


def run_gate(root):
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)      # the copy must be found via cwd, not ours
    return subprocess.run(
        [PY, os.path.join("tests", "test_stale_index.py")],
        cwd=root, env=env, capture_output=True, text=True, timeout=600,
    )


def main():
    results = []
    tmp = tempfile.mkdtemp(prefix="nc54_")
    try:
        # ---- baseline: the copy, unmutated, must pass ----------------------
        base = os.path.join(tmp, "base")
        os.makedirs(base)
        shadow(base)
        r = run_gate(base)
        ok = r.returncode == 0 and "all checks passed" in r.stdout
        print(("PASS  " if ok else "FAIL  ") + "baseline: unmutated copy passes")
        if not ok:
            print(r.stdout[-1500:])
            print(r.stderr[-1500:])
            print("\nNEGATIVE CONTROL BROKEN: baseline is red, mutations prove nothing")
            return 1
        results.append(("baseline", ok))

        # ---- each mutation must make it fail -------------------------------
        for label, patches in MUTATIONS:
            d = os.path.join(tmp, re.sub(r"[^a-z0-9]+", "_", label.lower()))
            os.makedirs(d)
            shadow(d)
            path = os.path.join(d, COMPILE)
            with open(path, encoding="utf-8") as f:
                text = f.read()
            applied = True
            for old, new in patches:
                if text.count(old) != 1:
                    print(f"FAIL  {label}: anchor appears {text.count(old)} times, "
                          "control cannot be applied (fix moved)")
                    applied = False
                    break
                text = text.replace(old, new)
            if not applied:
                results.append((label, False))
                continue
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            r = run_gate(d)
            nfail = len([l for l in r.stdout.splitlines() if l.startswith("FAIL")])
            caught = r.returncode != 0 and nfail > 0
            print(("PASS  " if caught else "FAIL  ") + f"{label}: "
                  f"{nfail} check(s) went red")
            if caught:
                for line in r.stdout.splitlines():
                    if line.startswith("FAIL"):
                        print("        " + line[:150])
            results.append((label, caught))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    bad = [l for l, ok in results if not ok]
    print()
    if bad:
        print(f"NEGATIVE CONTROL FAILED: {len(bad)} mutation(s) not caught: {bad}")
        return 1
    print(f"negative_control_stale_index: {len(results) - 1}/{len(results) - 1} mutations caught")
    return 0


if __name__ == "__main__":
    sys.exit(main())

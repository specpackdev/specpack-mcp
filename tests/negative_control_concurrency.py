#!/usr/bin/env python3
"""Negative control for tests/test_concurrency.py.

A test that has never failed is not evidence (rule from cycles 13-35). This
copies the package to a temp tree, restores the cycle-35 serial read loop —
`for line in sys.stdin: … handle() … write()`, one request at a time — and
requires test_concurrency.py to FAIL against it.

It must fail for the right reason: the checks about answering while a call is in
flight, and about the in-flight cap, are the ones that have to break. If the
mutant builds and the test still passes, the test is protecting nothing and this
control exits non-zero.
"""
import os
import re
import shutil
import subprocess
import sys

ROOT = os.environ.get("SPECPACK_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tmp_mutant_concurrency")
MUT = os.path.abspath(MUT)

OLD_LOOP = '''def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(USAGE, end="", file=sys.stderr)
        return 2
    try:
        index = Index(argv[0])
    except IndexLoadError as exc:
        print(f"specpack: {exc}", file=sys.stderr)
        return 1
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        batch = req if isinstance(req, list) else [req]
        for r in batch:
            if not isinstance(r, dict):
                continue
            resp = handle(index, r)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\\n")
                sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def build_mutant():
    if os.path.isdir(MUT):
        shutil.rmtree(MUT)
    os.makedirs(MUT)
    shutil.copytree(os.path.join(ROOT, "specpack"), os.path.join(MUT, "specpack"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    path = os.path.join(MUT, "specpack", "mcp_server.py")
    src = open(path).read()

    start = src.index("def main(argv=None):")
    mutant = src[:start] + OLD_LOOP
    # The dispatcher must go too, or the mutant keeps the fix it is supposed to lack.
    again = mutant.index("class _Dispatcher:")
    keep_head, tail = mutant[:again], mutant[again:]
    end_of_class = tail.index("\ndef main(argv=None):")
    mutant = keep_head + tail[end_of_class + 1:]
    open(path, "w").write(mutant)

    check = subprocess.run([sys.executable, "-c", "import compileall,sys; sys.exit(0 if compileall.compile_file(sys.argv[1], quiet=2) else 1)", path],
                           capture_output=True, text=True)
    if check.returncode != 0:
        print("CONTROL BROKEN: mutant does not compile")
        print(check.stdout[-2000:], check.stderr[-2000:])
        sys.exit(2)
    return path


def main():
    path = build_mutant()
    src = open(path).read()
    if "_Dispatcher" in src:
        print("CONTROL BROKEN: _Dispatcher survived into the mutant")
        sys.exit(2)
    if "for line in sys.stdin:" not in src:
        print("CONTROL BROKEN: the old serial loop was not restored")
        sys.exit(2)

    env = dict(os.environ)
    env["SPECPACK_ROOT"] = MUT
    env["PYTHONPATH"] = MUT
    # cwd must be the mutant too: `python -m specpack` puts the *cwd* at the
    # front of sys.path, ahead of PYTHONPATH. Cycle 35's control lied exactly
    # here — it ran the test against the pristine tree and called the result
    # evidence.
    run = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "test_concurrency.py")],
                         capture_output=True, text=True, env=env, timeout=600, cwd=MUT)
    out = run.stdout + run.stderr
    caught = [ln.strip() for ln in out.splitlines() if "[FAIL]" in ln]

    print(out[-3000:])
    print()
    if run.returncode == 0:
        print("CONTROL FAILED: test_concurrency.py PASSED on the serial-loop mutant")
        print("That test protects nothing. Fix the test, not the control.")
        return 1

    must = ["search answered while the call was in flight"]
    missing = [m for m in must if not any(m in c for c in caught)]
    if missing:
        print(f"CONTROL WEAK: the mutant failed, but not for the expected reason(s): {missing}")
        return 1
    print(f"CONTROL PASSED: the serial loop is caught by {len(caught)} check(s)")
    for c in caught:
        print("   caught:", c)
    return 0


if __name__ == "__main__":
    sys.exit(main())

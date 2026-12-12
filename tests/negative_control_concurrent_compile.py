#!/usr/bin/env python3
"""Cycle 55 negative control: does tests/test_concurrent_compile.py actually
guard the locking fix, or does it pass on unlocked code too?

Each mutation rebuilds one half of the pre-fix behaviour inside a SHADOW COPY of
the tree (package + tests + examples) and runs the gate test FROM the copy.
Running from the copy matters: `python -m specpack` puts the current directory
first on sys.path, and cycle 46 already produced a control that protected
nothing because it exercised the real tree.

Five independent halves:
  M1 no lock at all in the writer (the pre-cycle-55 state)
  M2 the lock is taken but the build publishes anyway when it cannot get it
     (a lock that decorates instead of guarding)
  M3 the reader ignores the lock and reads the four files anyway (a server can
     still read a half-published index)
  M4 timeout is infinite in practice (a build waits instead of refusing, so the
     refusal path never happens and a caller hangs)
  M5 the writer takes the lock but releases it before publishing (the window is
     open again, which is the defect)
  M6 the reader takes the pre-fix `blocking=False` path, which polled the full
     default timeout and then read unheld (the defect the reader half had when
     this control was first written -- it caught 0 checks, which is how it was
     found)

First the unmutated copy must PASS. A control whose baseline is red says nothing.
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
SERVER = os.path.join("specpack", "mcp_server.py")
LOCKS = os.path.join("specpack", "_locks.py")

PUBLISH_ANCHOR = (
    "        lock = lock_dir(out_dir, exclusive=True)\n"
    "        try:\n"
    "            with lock:\n"
    "                _publish(stage, out_dir)\n"
)

MUTATIONS = [
    (
        "M1 writer takes no lock at all (pre-cycle-55)",
        [(COMPILE, [[PUBLISH_ANCHOR,
                     "        lock = lock_dir(out_dir, exclusive=True)\n"
                     "        try:\n"
                     "            _publish(stage, out_dir)\n"
                     "            del lock\n"]])],
    ),
    (
        "M2 the lock is taken but publishing happens regardless",
        [(COMPILE, [[PUBLISH_ANCHOR,
                     "        lock = lock_dir(out_dir, exclusive=True, blocking=False)\n"
                     "        try:\n"
                     "            with lock:\n"
                     "                pass\n"
                     "            _publish(stage, out_dir)\n"]])],
    ),
    (
        "M3 the reader ignores the lock and reads the files anyway",
        [(SERVER, [["            with lock_dir(self.dir, exclusive=False,\n"
                    "                          timeout=_envnum(\"SPECPACK_READ_LOCK_TIMEOUT\", 5.0, float)):\n"
                    "                self._read_files()",
                    "            if True:\n"
                    "                self._read_files()"]])],
    ),
    (
        "M6 the reader waits on the old non-blocking path instead of refusing",
        [(SERVER, [["            with lock_dir(self.dir, exclusive=False,\n"
                    "                          timeout=_envnum(\"SPECPACK_READ_LOCK_TIMEOUT\", 5.0, float)):\n"
                    "                self._read_files()",
                    "            with lock_dir(self.dir, exclusive=False, blocking=False):\n"
                    "                self._read_files()"]])],
    ),
    (
        "M4 waiting forever instead of refusing",
        [(LOCKS, [["            self.held = _acquire(self.fd, self.exclusive, self.timeout)",
                   "            self.held = _acquire(self.fd, self.exclusive, 3600.0)"]])],
    ),
    (
        "M5 the writer takes the lock SHARED, so two builds do not exclude each other",
        [(COMPILE, [["        lock = lock_dir(out_dir, exclusive=True)\n",
                     "        lock = lock_dir(out_dir, exclusive=False)\n"]])],
    ),
]


def shadow(dst):
    for name in ("specpack", "tests", "examples"):
        src = os.path.join(HERE, name)
        if not os.path.isdir(src):
            continue
        shutil.copytree(src, os.path.join(dst, name),
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def run_gate(root):
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    return subprocess.run([PY, os.path.join("tests", "test_concurrent_compile.py")],
                          cwd=root, env=env, capture_output=True, text=True, timeout=900)


def main():
    results = []
    tmp = tempfile.mkdtemp(prefix="nc55_")
    try:
        base = os.path.join(tmp, "base")
        os.makedirs(base)
        shadow(base)
        r = run_gate(base)
        ok = r.returncode == 0 and "all checks passed" in r.stdout
        print(("PASS  " if ok else "FAIL  ") + "baseline: unmutated copy passes")
        if not ok:
            print(r.stdout[-2000:])
            print(r.stderr[-2000:])
            print("\nNEGATIVE CONTROL BROKEN: baseline is red, mutations prove nothing")
            return 1
        results.append(("baseline", ok))

        for label, edits in MUTATIONS:
            d = os.path.join(tmp, re.sub(r"[^a-z0-9]+", "_", label.lower()))
            os.makedirs(d)
            shadow(d)
            applied = True
            for rel, patches in edits:
                path = os.path.join(d, rel)
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                for old, new in patches:
                    if text.count(old) != 1:
                        print(f"FAIL  {label}: anchor in {rel} appears "
                              f"{text.count(old)} times (fix moved)")
                        applied = False
                        break
                    text = text.replace(old, new)
                if not applied:
                    break
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            if not applied:
                results.append((label, False))
                continue
            r = run_gate(d)
            nfail = len([l for l in r.stdout.splitlines() if l.startswith("FAIL")])
            caught = r.returncode != 0 and nfail > 0
            print(("PASS  " if caught else "FAIL  ") + f"{label}: {nfail} check(s) went red")
            if caught:
                for line in r.stdout.splitlines():
                    if line.startswith("FAIL"):
                        print("        " + line[:170])
            results.append((label, caught))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    bad = [l for l, okk in results if not okk]
    print()
    if bad:
        print(f"NEGATIVE CONTROL FAILED: {len(bad)} mutation(s) not caught: {bad}")
        return 1
    print(f"negative_control_concurrent_compile: "
          f"{len(results) - 1}/{len(results) - 1} mutations caught")
    return 0


if __name__ == "__main__":
    sys.exit(main())

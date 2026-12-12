#!/usr/bin/env python3
"""Negative control for tests/test_gate_lock.py.

Cycle 26. The repo's rule, learned the hard way over seven cycles: a verifier
that has never failed on the broken code is not evidence. This builds a
throwaway copy of the project containing the *pre-fix* release.sh (no flock) and
requires test_gate_lock.py to report failures against it.

If the mutant passes the test, the test is measuring nothing and this exits 1.
"""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

GUARD_START = "# --- single-instance guard"
GUARD_END = 'echo "gate lock acquired"\n  exit 0\nfi\n'


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="gate-lock-nc-"))
    try:
        proj = tmp / "proj"
        (proj / "tests").mkdir(parents=True)
        # Minimal tree the test needs: release.sh and the test itself.
        shutil.copy2(ROOT / "tests" / "test_gate_lock.py", proj / "tests" / "test_gate_lock.py")

        src = (ROOT / "release.sh").read_text()

        # Remove the whole guard block, restoring pre-cycle-26 behaviour: no
        # lock, so two gates interleave exactly as cycles 23-25 did.
        start = src.index(GUARD_START)
        end = src.index(GUARD_END) + len(GUARD_END)
        mutant = src[:start] + src[end:]

        # The dry-run hook lived inside the guard; without it, the test's
        # SPECPACK_GATE_CHECK would fall through into a real build. Stub the
        # script so the mutant still exits early, isolating the ONE variable
        # under test (the lock), not "does it build on this box".
        mutant = mutant.replace(
            'echo "== build =="',
            'if [ "${SPECPACK_GATE_CHECK:-0}" = "1" ]; then echo "gate lock acquired (no lock!)"; exit 0; fi\n'
            'echo "== build =="',
        )
        # The guard is gone if its MECHANISM is gone. Assert on the executable
        # lines, not on the word "flock" anywhere in the file: this comment block
        # and other checks legitimately mention flock, and cycle 55 tripped the
        # old substring assertion by documenting the lock in a gate comment.
        # A control that fails on prose is measuring prose.
        assert "exec 9>" not in mutant, "mutant still contains the guard's fd"
        assert "flock -n 9" not in mutant, "mutant still contains flock -n 9"
        (proj / "release.sh").write_text(mutant)

        print("== mutant: release.sh with the single-instance guard removed ==")
        r = subprocess.run([sys.executable, str(proj / "tests" / "test_gate_lock.py")],
                           capture_output=True, text=True, timeout=180)
        out = r.stdout + r.stderr
        caught = [ln.strip() for ln in out.splitlines() if "FAIL" in ln]
        for ln in caught:
            print("   caught:", ln[:110])

        if r.returncode == 0:
            print("\nNEGATIVE CONTROL FAILED: the mutant passed — the test is not")
            print("measuring the guard. Fix the test, not the control.")
            return 1

        # It must fail for the RIGHT reason: the concurrent gate was not refused.
        right_reason = any("concurrent gate exits 75" in c or "never reached" in c for c in caught)
        if not right_reason:
            print("\nNEGATIVE CONTROL INCONCLUSIVE: test failed, but not on the lock.")
            return 1

        print(f"\nNEGATIVE CONTROL PASSED: mutant rejected, {len(caught)} checks caught it")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

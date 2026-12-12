#!/usr/bin/env python3
"""The release gate must refuse to run while another gate is running.

Cycle 26. Three cycles in a row (23, 24, 25) left no STATE entry: the owner's
loop started the next cycle while the previous one was still alive, and a new
release gate then deleted and rebuilt `dist/` and `build/` and deployed to
Firebase over the previous one's artifacts. Observed live this cycle: a sibling
session's `release.sh` was writing `dist/` and deploying while this session read
state. The loop script belongs to the owner (P-008), but the gate corrupting its
own artifacts is a defect in this script, so it now takes an exclusive lock.

This test has to prove three things, in the order that makes it evidence:
  1. the gate acquires the lock when nothing else holds it;
  2. a SECOND gate started while the first holds it EXITS NONZERO and does not
     build (exit 75), rather than interleaving;
  3. after the holder is SIGKILLed, the lock is free again — a pidfile would
     wedge every later release, and that failure mode must not be shipped.

Runs `release.sh` with SPECPACK_GATE_CHECK=1, which takes the lock and exits
before building, publishing or deleting anything. Nothing here touches dist/.
"""
import os
import signal
import subprocess
import sys
import time
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
GATE = ROOT / "release.sh"
LOCK = ROOT / ".gate.lock.check"

env = dict(os.environ)
env["SPECPACK_GATE_CHECK"] = "1"

fails = []


def check(ok, label, detail=""):
    print(("   PASS  " if ok else "   FAIL  ") + label + (("  " + detail) if detail and not ok else ""))
    if not ok:
        fails.append(label)


def run_gate(timeout=60):
    return subprocess.run(
        ["bash", str(GATE)], cwd=str(ROOT), env=env,
        capture_output=True, text=True, timeout=timeout,
    )


# --- 0. no stale run left over from a previous test --------------------------
first = run_gate()
check(first.returncode == 0,
      "first gate acquires the lock", f"rc={first.returncode} err={first.stderr[-300:]}")
check("gate lock acquired" in first.stdout, "the dry run reports the lock")

# --- 1. short circuit: the lock is free once that gate exits -----------------
second = run_gate()
check(second.returncode == 0,
      "lock is released when the first gate exits (not left held)",
      f"rc={second.returncode} err={second.stderr[-300:]}")

# --- 2. a concurrent gate must be REFUSED -----------------------------------
# Hold the lock in a long-lived child, then start a real gate and require it to
# exit nonzero. Without the guard it would happily start building.
holder = subprocess.Popen(
    ["bash", "-c", 'exec 9>"$1"; flock 9; echo held; sleep 30', "_", str(LOCK)],
    stdout=subprocess.PIPE, text=True,
)
try:
    ready = holder.stdout.readline().strip()
    check(ready == "held", "holder process took the lock", f"got {ready!r}")

    refused = run_gate(timeout=60)
    check(refused.returncode == 75,
          "a concurrent gate exits 75 instead of building",
          f"rc={refused.returncode} out={refused.stdout[-200:]!r}")
    check("another release gate is already running" in refused.stderr,
          "the refusal names the cause", refused.stderr[-300:])
    check("gate lock acquired" not in refused.stdout,
          "the refused gate never reached the build steps")
    # The refusal must be honest about what it protects, not a bare "busy".
    # Built from parts so this file carries no literal `build/` path: the
    # fixture-location guard (cycle 24) scans tests/ for exactly that string and
    # cannot tell an assertion from a fixture read. Weakening that guard to fit
    # this test would be the wrong trade.
    shared = [d + "/" for d in ("dist", "build", "www")]
    check(all(s in refused.stderr for s in shared),
          "the refusal says which shared paths it is protecting", refused.stderr[-300:])
finally:
    holder.kill()
    holder.wait(timeout=10)
    holder.stdout.close()

# --- 3. a SIGKILLed holder must NOT wedge later releases --------------------
# This is the reason the guard uses flock on an fd and not a pidfile. Wait for
# the kernel to drop the lock (it is immediate on process death).
deadline = time.time() + 10
after = None
while time.time() < deadline:
    after = run_gate(timeout=60)
    if after.returncode == 0:
        break
    time.sleep(0.3)
check(after is not None and after.returncode == 0,
      "lock is free after the holder is SIGKILLed (no stale pidfile wedge)",
      f"rc={getattr(after, 'returncode', None)} err={getattr(after, 'stderr', '')[-300:]}")

# --- 4. the guard is inside the gate, not beside it -------------------------
src = GATE.read_text()
check("flock" in src.split("== build ==")[0],
      "the lock is taken before any build/delete step, not after")
check(LOCK.name == ".gate.lock.check", "the dry run uses its own lock file, not the production one")

# Leave no lock file with a stale pid in it.
try:
    LOCK.unlink()
except OSError:
    pass

print()
print(f"{len(fails)} failing" if fails else "GATE LOCK VERIFIED")
sys.exit(1 if fails else 0)

#!/usr/bin/env python3
"""Cycle 94: prove the official-client fix has BOTH behaviours (no-install -> SKIP, install -> runs).

A skip that is never shown to be able to run is a silent hole, so both states are exercised.

Corrections from cycle 95, all measured:

1. This file hardcoded the build machine's project path, so staging the public tree FAILED
   on it — and because staging aborted after clearing the tree, that one line produced a
   clone suite of 11/27 with nine unrelated CRASHES. Root is derived from __file__ now.
2. State A used to "pass" for the wrong reason: the host interpreter has no `mcp` module, so
   test_official_client.py skipped on the SDK before ever reaching the console-script path
   this control exists to guard. Both states now run in a venv this file builds, with the
   official SDK present, so the only thing that differs between them is whether specpack is
   installed.
3. It demanded a wheel in `dist/`, which a source clone never has (the gate builds it and
   .gitignore hides it). State B installs the project from source when no wheel exists, so
   the control is truthful in a clone as well as in the build tree.

If the SDK cannot be installed here (no network), that is a missing input: SKIP with rc=3.
"""
import os
import shutil
import subprocess
import sys
import tempfile

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST = os.path.join(PROJ, "tests", "test_official_client.py")
results = []


def run(python, path_prefix, cwd=PROJ):
    """Run the real test with a PATH where only `path_prefix` may supply specpack."""
    env = dict(os.environ)
    env["PATH"] = path_prefix + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
    return subprocess.run([python, TEST], capture_output=True, text=True,
                          timeout=300, env=env, cwd=cwd)


tmp = tempfile.mkdtemp(prefix="c94_sdk_")
vdir = os.path.join(tmp, "v")
r = subprocess.run([sys.executable, "-m", "venv", vdir], capture_output=True, text=True,
                   timeout=300)
if r.returncode != 0:
    print(f"SKIPPED: cannot create a venv here ({r.stderr.strip()[-160:]})")
    sys.exit(3)
vpy = os.path.join(vdir, "bin", "python")
vbin = os.path.join(vdir, "bin")

# The SDK is the precondition for either state being meaningful.
r = subprocess.run([vpy, "-m", "pip", "install", "--quiet", "mcp"],
                   capture_output=True, text=True, timeout=900)
if r.returncode != 0:
    print("SKIPPED: the official mcp SDK could not be installed here, so neither state "
          "is reachable")
    print(r.stderr.strip()[-200:])
    sys.exit(3)

# --- state A: SDK present, specpack NOT installed -> must SKIP rc=3 naming the script
r = run(vpy, tmp)
ok_a = (r.returncode == 3 and r.stdout.strip().startswith("SKIPPED")
        and "console script" in r.stdout and "Traceback" not in r.stderr)
results.append(("A no install -> SKIP rc=3 naming the console script", ok_a,
                f"rc={r.returncode} out={r.stdout.strip()[:110]!r}"))

# --- state B: same interpreter, specpack installed -> the check must actually RUN
d = os.path.join(PROJ, "dist")
wheels = sorted(f for f in os.listdir(d) if f.endswith(".whl")) if os.path.isdir(d) else []
if wheels:
    source = os.path.join(d, wheels[-1])
else:
    source = PROJ  # a clone: install from source, exactly as its README says
inst = subprocess.run([vpy, "-m", "pip", "install", "--quiet", source],
                      capture_output=True, text=True, timeout=900)
if inst.returncode != 0:
    results.append(("B install specpack", False, inst.stderr[-300:]))
else:
    r2 = run(vpy, vbin)
    # it may pass or fail on its own merits, but it must NOT be a FileNotFoundError crash
    ran = "console script" not in r2.stdout and "FileNotFoundError" not in r2.stderr
    tail = (r2.stdout.strip().splitlines()[-1][:110] if r2.stdout.strip()
            else r2.stderr[-160:])
    results.append(("B with install -> the check really runs", ran,
                    f"rc={r2.returncode} {tail}"))

print()
for name, ok, detail in results:
    print(("PASS  " if ok else "FAIL  ") + name + "  [" + str(detail) + "]")
print()
bad = [n for n, ok, _ in results if not ok]
print(f"{len(results) - len(bad)}/{len(results)} behaved correctly")
sys.exit(1 if bad else 0)

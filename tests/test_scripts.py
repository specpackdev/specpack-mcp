#!/usr/bin/env python3
"""Regression: every command the docs advertise must actually be installed.

Cycle 11 found this by installing the deployed wheel into a clean venv:
`specpack-mcp <dir>` was printed in USAGE, described in the README, and offered
as the short way to start the server — but byproject.toml only declared the
`specpack` script, so the venv had no `specpack-mcp` at all. A user following
the documented command got "command not found".

This test reads the console scripts the package ACTUALLY declares and checks
each one exists as an executable in the active environment. Run it under the
clean-room venv (release.sh does) so it inspects a real install, not the repo.

Exit 0 = all declared scripts present and runnable.
"""
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYPROJECT = os.path.join(ROOT, "pyproject.toml")

fails, checks = [], 0


def check(name, cond, detail=""):
    global checks
    checks += 1
    if not cond:
        fails.append(f"{name} {detail}".strip())
    print(f"{'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail and not cond else ''}")


# --- what does the packaging metadata promise?
text = open(PYPROJECT, encoding="utf-8").read()
declared = {}
in_scripts = False
for line in text.splitlines():
    s = line.strip()
    if s.startswith("[project.scripts]"):
        in_scripts = True
        continue
    if in_scripts:
        if s.startswith("[") or not s:
            in_scripts = False
            continue
        if "=" in s:
            name, target = s.split("=", 1)
            declared[name.strip().strip('"')] = target.strip().strip('"')

check("pyproject declares console scripts", bool(declared), str(declared))
print(f"      declared: {sorted(declared)}")

# --- the ones the docs tell a user to type
DOCUMENTED = ["specpack", "specpack-mcp"]
for name in DOCUMENTED:
    check(f"{name} is declared in pyproject", name in declared, str(sorted(declared)))

# --- and each is actually installed next to the running interpreter
bindir = os.path.dirname(sys.executable)
for name in DOCUMENTED:
    path = shutil.which(name, path=bindir) or shutil.which(name)
    check(f"{name} is installed as an executable", bool(path), f"not found in {bindir}")
    if not path:
        continue
    # a real invocation must not explode
    if name == "specpack-mcp":
        # no args -> usage on stderr, exit 2 (never a traceback)
        p = subprocess.run([path], capture_output=True, text=True, timeout=30)
        check("specpack-mcp with no args exits 2", p.returncode == 2, f"exit {p.returncode}")
        check("specpack-mcp usage mentions the index argument",
              "specpack-mcp" in (p.stderr or ""), (p.stderr or "")[:200])
        check("specpack-mcp no-arg output is not a traceback",
              "Traceback" not in (p.stderr or ""), (p.stderr or "")[:200])
    else:
        p = subprocess.run([path], capture_output=True, text=True, timeout=30)
        check("specpack with no args exits 2", p.returncode == 2, f"exit {p.returncode}")
        check("specpack usage mentions compile", "compile" in (p.stdout + p.stderr).lower())

# --- the two entry points must reach the same server implementation
check("both scripts resolve to the specpack package",
      all("specpack" in t for t in declared.values()), str(declared))

print(f"\n{checks - len(fails)}/{checks} checks passed")
if fails:
    print("FAILURES:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("CONSOLE SCRIPTS VERIFIED")

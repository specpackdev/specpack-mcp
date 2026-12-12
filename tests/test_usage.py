#!/usr/bin/env python3
"""Guard: every `specpack compile ...` instruction we print must be runnable.

Cycle 15 found `mcp_server.py` telling a user whose spec has only a relative
server url to run `specpack compile <spec> <out> --base-url ...` — a form the
CLI never accepted (it needs `-o`). The message was in the *failure* path, so
the user had already hit one error and was then handed a second one. Cycle 11
found the same class of defect for a documented command; this makes the class
non-repeatable: every usage string in the package is parsed with argparse's own
parser and must accept its own example.

Run: python tests/test_usage.py   (also in release.sh)
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from specpack.compile import build_parser  # noqa: E402

checks = passed = 0


def chk(label, cond, extra=""):
    global checks, passed
    checks += 1
    if cond:
        passed += 1
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}" + (f"  -> {extra}" if extra else ""))


# The example we publish, in the exact shape a user reads.
EXAMPLES = [
    "specpack compile openapi.yaml -o ./mcp-github",
    "specpack compile openapi.yaml -o ./mcp-api --base-url https://api.example.com",
    "specpack compile spec.json -o ./out",
    # Cycle 51: a URL is an input, and the README now prints one. If the
    # parser ever stops accepting it, the published example becomes a lie.
    "specpack compile https://petstore3.swagger.io/api/v3/openapi.json -o ./mcp-pets",
]

print("1. published examples parse with the real parser")
parser = build_parser()
for ex in EXAMPLES:
    argv = ex.split()[2:]  # drop "specpack compile"
    try:
        ns = parser.parse_args(argv)
        ok = bool(ns.spec) and bool(ns.out)
        chk(ex, ok, str(ns))
    except SystemExit as e:
        chk(ex, False, f"parser rejected it (exit {e.code})")

print("\n2. no usage string in the package uses the positional OUT form")
# Pattern: "specpack compile <something> <something>" without -o between them.
BAD = re.compile(r"specpack compile\s+[<\"]\S+[>\"]?\s+[<\"]\S+[>\"]+")
files = sorted((ROOT / "specpack").glob("*.py")) + [ROOT / "README.md"]
offenders = []
for f in files:
    for i, line in enumerate(f.read_text().splitlines(), 1):
        if BAD.search(line) and " -o " not in line:
            offenders.append(f"{f.name}:{i}: {line.strip()[:110]}")
chk("no positional-out instructions", not offenders, "; ".join(offenders))

print("\n3. the relative-base-url failure message names a runnable command")
src = (ROOT / "specpack" / "mcp_server.py").read_text()
m = re.search(r'"recompile with an explicit base, e\.g\. "\s*\n?\s*"([^"]+)"', src)
chk("message found", m is not None)
if m:
    advice = m.group(1)
    chk("advice contains -o", " -o " in advice, advice)
    chk("advice is not the dead positional form",
        not BAD.search(advice) or " -o " in advice, advice)

print(f"\n{passed}/{checks} passed")
sys.exit(0 if passed == checks else 1)

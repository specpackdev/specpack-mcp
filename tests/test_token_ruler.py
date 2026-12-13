"""Cycle 29: no script may publish a token figure measured with chars/3.6.

Cycle 8 measured the `chars / 3.6` estimate as ~31% overstated and banned it from
every published number. Nine cycles later two producers still used it:

    verify_launch_claims.py  -> reported tools/list 440 while the wire is 408
    wild_test.py             -> the source of the "7/7 specs" session numbers

That is worse than a stale constant: the launch text's own "re-measure in the same
cycle" step produced a number that contradicted the page it was checking, and the
gap had nothing to do with the product. A constant can be bumped; a wrong ruler is
invisible by construction.

Detection is by AST, not by grepping text. My first two versions matched docstrings
and comments that *document* the ban and reported six failures on a correct tree —
the eighth cycle in a row where the verifier, not the product, was the thing that
was wrong. Only a division whose divisor is the literal 3.6 is a defect.

The wire is the only ruler that matters, so this file also proves the server's real
stdout line measures 408 tokens: counting a re-serialization of the parsed response
gives 411 (default separators) or 341 (compact), neither of which is what a client
pays.
"""
import ast
import json
import os
import subprocess
import sys

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}" + (f"  [{detail}]" if detail else ""))
    else:
        fail += 1
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))


PRODUCERS = [
    "verify_launch_claims.py",
    "wild_test.py",
    "bench_all.py",
    "bench_agent_task.py",
    "bench_incumbent_bpe.py",
    "bench_stripe_bpe.py",
]


def divisions_by_three_point_six(path):
    """Every real `/ 3.6` in the module's CODE (comments and docstrings are gone)."""
    tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            right = node.right
            if isinstance(right, ast.Constant) and right.value == 3.6:
                bad.append(getattr(node, "lineno", 0))
    return bad


# --- 1. no producer may do the banned arithmetic
for name in PRODUCERS:
    p = os.path.join(PROJ, name)
    if not os.path.exists(p):
        check(f"{name} exists", False, "missing producer")
        continue
    hits = divisions_by_three_point_six(p)
    check(f"{name} does not measure with chars/3.6", not hits, f"lines {hits}")

# --- 2. the two launch-facing producers must refuse rather than approximate
for name in ("verify_launch_claims.py", "wild_test.py"):
    src = open(os.path.join(PROJ, name), encoding="utf-8").read()
    check(f"{name} loads a real tokenizer", "o200k_base" in src)
    check(f"{name} exits instead of approximating without tiktoken",
          "sys.exit" in src and "tiktoken is required" in src)

# --- 3. the wire is the ruler
FIX = os.path.join(PROJ, "_tok_guard_idx")
os.makedirs(FIX, exist_ok=True)
spec = {
    "openapi": "3.0.0",
    "info": {"title": "tok guard", "version": "1"},
    "paths": {"/pets": {"get": {"operationId": "listPets", "summary": "List pets",
                                "responses": {"200": {"description": "ok"}}}}},
}
spec_path = os.path.join(FIX, "s.json")
open(spec_path, "w").write(json.dumps(spec))
r = subprocess.run([sys.executable, "-m", "specpack", "compile", spec_path, "-o", FIX + "/idx"],
                   capture_output=True, text=True, cwd=PROJ)
check("guard fixture compiles", r.returncode == 0, (r.stderr or "").strip()[:60])

p = subprocess.Popen([sys.executable, os.path.join(PROJ, "specpack", "mcp_server.py"),
                      FIX + "/idx"],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
                     stderr=subprocess.DEVNULL)
p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                                     "clientInfo": {"name": "g", "version": "1"}}}) + "\n")
p.stdin.flush()
p.stdout.readline()
p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list",
                          "params": {}}) + "\n")
p.stdin.flush()
wire = p.stdout.readline().rstrip("\n")
p.stdin.close()
p.wait(timeout=20)

parsed = json.loads(wire)
tools = parsed["result"]["tools"]
check("tools/list answers on the wire", len(tools) == 3, f"{len(tools)} tools")

# The grep ban must be on DIVISION nodes only: prove the helper itself is clean
# but a planted division is caught, so this control cannot rot into a no-op.
_planted = os.path.join(PROJ, "_tok_guard_idx", "_planted.py")
open(_planted, "w").write("def f(s):\n    return round(len(s) / 3.6)\n")
check("a planted chars/3.6 division IS caught", bool(divisions_by_three_point_six(_planted)),
      f"{divisions_by_three_point_six(_planted)}")

try:
    import tiktoken
    enc = tiktoken.get_encoding("o200k_base")
    n_wire = len(enc.encode(wire))
    compact = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
    default = json.dumps(parsed, ensure_ascii=False)
    # The server writes json.dumps(resp, ensure_ascii=False), so the honest
    # assertions are: the wire equals that encoding, differs from compact, and
    # differs from ensure_ascii=True. The last one is what produced the false
    # "440/411": escaping the em-dash in the description costs tokens, so a
    # verifier that re-encodes with defaults silently measures other bytes.
    escaped = json.dumps(parsed)
    check("wire tools/list stays in the 400-430 token band", 400 <= n_wire <= 430,
          f"{n_wire} tok")
    check("the wire equals an ensure_ascii=False re-encoding, not a compact one",
          n_wire == len(enc.encode(default)) and n_wire != len(enc.encode(compact)),
          f"wire={n_wire} default={len(enc.encode(default))} compact={len(enc.encode(compact))}")
    check("counting with ensure_ascii=True would overstate the surface",
          len(enc.encode(escaped)) > n_wire,
          f"ensure_ascii=True gives {len(enc.encode(escaped))} vs wire {n_wire}")
except ImportError:
    check("tiktoken available for the token check", False, "tiktoken missing")

print(f"\n{ok}/{ok + fail} checks passed")
# the fixture dir must not survive inside the source tree (cycle 24's lesson:
# a build tool owns build/, so test artifacts do not belong in the repo)
import shutil
shutil.rmtree(FIX, ignore_errors=True)
if fail:
    print("FAILURES:", fail)
    sys.exit(1)
print("TOKEN RULER VERIFIED")

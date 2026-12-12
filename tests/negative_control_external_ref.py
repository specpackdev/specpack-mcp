#!/usr/bin/env python3
"""Negative control for tests/test_external_ref.py.

A test that has never failed is not evidence. This reverts the external-$ref
support in a throwaway copy of the package and requires the gate test to FAIL.

Two mutations, run separately, because together they mask each other:

  A. `Spec.resolve` refuses any ref that is not a local `#/...` pointer —
     i.e. the pre-cycle-28 behaviour: external refs silently ignored.
  B. the root-document `$ref` follow is removed from `specload`, so a root
     that is nothing but a pointer is rejected as "not an OpenAPI document".

Both must be caught. Anchors on function/condition text, never on line numbers.
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def clone(tmp, tag):
    dst = os.path.join(tmp, tag)
    shutil.copytree(ROOT, dst, ignore=shutil.ignore_patterns(
        "build", "dist", "probe*", "corpus_out", "__pycache__", "*.egg-info",
        "node_modules", "probe_batch", ".gate.lock*", "tests/corpus"))
    return dst


def run_test(dst):
    p = subprocess.run([sys.executable, "tests/test_external_ref.py"], cwd=dst,
                       capture_output=True, text=True, timeout=300)
    return p.returncode, p.stdout + p.stderr


def mutate_external(dst):
    """A: external refs are not followed at all (pre-fix compile)."""
    path = os.path.join(dst, "specpack", "compile.py")
    src = open(path).read()
    anchor = '        if ref.startswith("#"):\n'
    assert anchor in src, "anchor for local-ref branch not found"
    replacement = (
        '        if ref.startswith("#"):\n'
        '            target = resolve_pointer(doc, ref)\n'
        '            return (target, ctx) if target is not None else None\n'
        '        return None  # MUTANT: external refs ignored\n'
    )
    # Replace the whole local-ref block with a version that stops after it.
    start = src.index(anchor)
    end = src.index('        file_part, _, frag = ref.partition("#")', start)
    open(path, "w").write(src[:start] + replacement + "        return None\n" + src[end:])


def mutate_root_ref(dst):
    """B: a root document that is a bare $ref is not followed."""
    path = os.path.join(dst, "specpack", "specload.py")
    src = open(path).read()
    anchor = '        if not (isinstance(doc.get("$ref"), str) and len(doc) <= 2):\n'
    assert anchor in src, "anchor for root-ref follow not found"
    open(path, "w").write(src.replace(anchor, "        if True:\n", 1))


ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}" + (f"  [{detail}]" if detail else ""))
    else:
        fail += 1
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))


with tempfile.TemporaryDirectory() as tmp:
    # Sanity: the unmutated copy must PASS, or the control proves nothing.
    base = clone(tmp, "clean")
    code, out = run_test(base)
    check("unmutated copy passes the gate test", code == 0,
          (out.strip().splitlines() or [""])[-1])

    a = clone(tmp, "mutant_a")
    mutate_external(a)
    code, out = run_test(a)
    fails = [l for l in out.splitlines() if l.startswith("FAIL")]
    check("mutant A (no external refs) is caught", code != 0, f"{len(fails)} failing checks")
    check("mutant A fails on the operations count, not something unrelated",
          any("split spec compiles" in l for l in fails), fails[0][:70] if fails else "")

    b = clone(tmp, "mutant_b")
    mutate_root_ref(b)
    code, out = run_test(b)
    fails = [l for l in out.splitlines() if l.startswith("FAIL")]
    check("mutant B (root $ref not followed) is caught", code != 0, f"{len(fails)} failing checks")
    check("mutant B fails on the root-ref check",
          any("root document that is itself" in l for l in fails), fails[0][:70] if fails else "")

print(f"\n{ok}/{ok + fail} checks passed")
sys.exit(0 if fail == 0 else 1)

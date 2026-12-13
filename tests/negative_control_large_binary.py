#!/usr/bin/env python3
"""Negative control: test_large_binary.py must FAIL on the pre-cycle-49 code.

Three independent halves of the fix, each reverted on its own, because each
protects a different thing and a single revert could hide a half that does
nothing:

  1. CLASSIFY-BEFORE-CAP — restore "read MAX_BODY+1, then decide whether the
     answer is binary". That is 0.1.13 exactly: a file over the read cap is
     never recognised as a file, so the caller gets page-size advice for a PDF.
  2. STREAM-TO-DISK — restore "over the inline cap, hand back size and sha256
     and no bytes". The 100 KB case: reported as binary, still unsaveable.
  3. ESCAPE-SAFE NAME — restore "use the operation id verbatim in the filename".
     A spec id of `../../../../tmp/pwned` then writes outside the save dir.

Each mutant is a COPY of the tree run with cwd=MUT, so `python -m`/sys.path
resolve the mutant rather than the pristine tree (the cycle-36 trap that
produced a control protecting nothing). The test prints the tree it serves.
"""
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
# Cycle 86: ROOT was the absolute maintainer path, so in a reader's clone this
# control mutated and served the MAINTAINER tree — it proved something about a
# tree the reader does not have, and wrote into it. Derived from the file's own
# location, the same control tests whatever tree it is shipped in.
#
# BASE was one fixed path, `.../scratch/bigbin49`. Two runs overlapped — the
# release gate's clone suite and a cycle's own suite — and the second
# `rmtree` + `mkdir` hit `OSError: [Errno 39] Directory not empty`, which the
# runner scores as CRASH and blames on the product. A control's work area must
# belong to the run, not to the tool.
BASE = pathlib.Path(tempfile.mkdtemp(prefix="bigbin49-"))

SERVER = ROOT / "specpack" / "mcp_server.py"

# --- 1. classify before the cap -------------------------------------------------
MUT1_OLD = """                first = r.read(HEAD_PROBE)
                if _is_binary_response(ctype_hdr, first):"""
MUT1_NEW = """                first = b""
                if False:"""

# --- 2. stream to disk ----------------------------------------------------------
MUT2_OLD = """                    if len(buffered) > B64_MAX:"""
MUT2_NEW = """                    if False:"""

# --- 3. escape-safe filename ----------------------------------------------------
MUT3_OLD = """        name = (f"{int(time.time())}-{_safe_stem(op_id)}-\""""
MUT3_NEW = """        name = (f"{int(time.time())}-{str(op_id)}-\""""


def make_mutant(tag, old, new):
    mut = BASE / tag
    if mut.exists():
        shutil.rmtree(mut)
    mut.mkdir(parents=True)
    shutil.copytree(ROOT / "specpack", mut / "specpack",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "tests", mut / "tests",
                    ignore=shutil.ignore_patterns("__pycache__", "js_client",
                                                  "ts_client", "node_modules",
                                                  "corpus"))
    target = mut / "specpack" / "mcp_server.py"
    src = target.read_text()
    if old not in src:
        return None, f"mutation anchor not found in {target}"
    target.write_text(src.replace(old, new, 1))
    return mut, ""


def run(mut):
    r = subprocess.run([sys.executable, "tests/test_large_binary.py"],
                       cwd=mut, capture_output=True, text=True)
    out = r.stdout.strip().splitlines()
    caught = [ln.strip() for ln in out if ln.strip().startswith("FAIL")]
    return r.returncode, caught, out


MUTANTS = [
    ("1-classify-before-cap", MUT1_OLD, MUT1_NEW,
     "a file over the read cap is recognised before the cap swallows it"),
    ("2-stream-to-disk", MUT2_OLD, MUT2_NEW,
     "a file over the inline cap is written to disk, not just measured"),
    ("3-escape-safe-name", MUT3_OLD, MUT3_NEW,
     "the operation id cannot escape the save directory"),
]


def main():
    # Prove the test passes on the real tree first: a mutant "caught" by a test
    # that fails everywhere proves nothing.
    rc, caught, _ = run(ROOT)
    print(f"pristine tree: exit={rc} fails={len(caught)}")
    if rc != 0:
        print("ABORT: the test does not pass on the fixed tree, so no mutant "
              "result would mean anything. Failing checks:")
        for c in caught:
            print(f"    {c}")
        return 1

    ok = True
    for tag, old, new, why in MUTANTS:
        mut, err = make_mutant(tag, old, new)
        if mut is None:
            print(f"  ABORT  {tag}: {err}")
            ok = False
            continue
        rc, caught, _ = run(mut)
        if rc == 0:
            print(f"  NOT CAUGHT  {tag}: the test passed on the mutant, so it "
                  f"does not protect a thing ({why})")
            ok = False
        else:
            print(f"  caught  {tag}: {len(caught)} check(s) fail — {why}")
            for c in caught[:3]:
                print(f"            {c}")

    if not ok:
        print("\nNEGATIVE CONTROL FAILED: at least one half of the fix is "
              "unprotected.")
        return 1
    print("\nNEGATIVE CONTROL OK: all three halves are protected by the test.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

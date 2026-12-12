"""Cycle 66: prove the new hash-identity guard catches the REAL cycle-65 failure.

Why not a hand-made dict. `tests/test_registry_listing.py` now has a control that flips one
hash to "f"*64 and requires rejection. That proves the comparison is wired, not that it would
have caught what actually happened: cycle 65 published the record naming f71d3a... while the
asset at that URL served 3b2bafff.... Both are well-formed 64-hex strings and both point at
a real URL, so only a comparison against the shipped bytes distinguishes them.

This builds a THROWAWAY copy of the project (submissions.json + pyproject.toml + dist/) with
the record restored to the exact cycle-65 state, runs the real gate test against it, and
requires the gate to go red. It also requires the unmodified copy to go GREEN first — a
control that only ever sees red proves nothing about which check fired.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJ = Path(__file__).resolve().parents[1]
PY = "/usr/bin/python3"
# The exact hash the live registry named for 0.1.22 while the asset served 3b2bafff...
POISON = "f71d3ab433c3392e72d0532b047f8797404d9d694acdf0b0f543c850b96c2d43"


def run_case(tmp, record_mutator, label, want_pass):
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "tests").mkdir(parents=True)
    (tmp / "dist").mkdir()
    # the record names checker/control/submit_tool paths, and the validator checks they exist;
    # a temp tree without them fails for a reason that has nothing to do with the hash
    shutil.copytree(PROJ / "tools", tmp / "tools")
    shutil.copy2(PROJ / "tests/test_registry_listing.py", tmp / "tests/")
    shutil.copy2(PROJ / "pyproject.toml", tmp / "pyproject.toml")
    for f in (PROJ / "dist").iterdir():
        if f.is_file():
            shutil.copy2(f, tmp / "dist" / f.name)
    data = json.loads((PROJ / "submissions.json").read_text())
    record_mutator(data)
    (tmp / "submissions.json").write_text(json.dumps(data, indent=1))

    p = subprocess.run([PY, "tests/test_registry_listing.py"], cwd=str(tmp),
                       capture_output=True, text=True)
    out = p.stdout + p.stderr
    ok = (p.returncode == 0) == want_pass
    fired = [ln for ln in out.splitlines() if "fileSha256 equals" in ln]
    print("%-4s %s  rc=%d  %s" % ("OK" if ok else "BAD", label, p.returncode,
                                  (fired[0].strip() if fired else "(check did not run)")))
    return ok


def main():
    if not list((PROJ / "dist").glob("*.mcpb")):
        print("no bundle in dist/ - the gate builds it first; nothing to compare against")
        return 1
    base = Path(tempfile.mkdtemp(prefix="rc66-"))

    def untouched(d):
        pass

    def poison(d):
        for e in d["submissions"]:
            if e.get("directory") == "registry.modelcontextprotocol.io":
                e["install_source"]["packages"][0]["fileSha256"] = POISON

    results = [
        run_case(base / "clean", untouched, "unmodified record is accepted (control sanity)", True),
        run_case(base / "poison", poison, "cycle-65 rotted hash is REJECTED", False),
    ]
    shutil.rmtree(base, ignore_errors=True)
    print("\n%d/%d cases behaved correctly" % (sum(results), len(results)))
    if all(results):
        print("NEGATIVE CONTROL OK: the guard fires on the failure that actually shipped")
        return 0
    print("NEGATIVE CONTROL FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())

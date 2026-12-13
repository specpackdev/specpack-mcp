#!/usr/bin/env python3
"""The sdist must actually ship the fixtures its own tests need.

Why this exists (cycle 27): tests/test_corpus_recall.py reads
tests/corpus/corpus.json.gz. MANIFEST.in said `recursive-include tests/corpus
*.json`, which does not match a `.json.gz` file, so the fixture was silently
left out of the sdist -- and the only symptom would be the recall test dying
with "corpus fixture missing" for anyone running it from the sdist. The gate
built and checked a wheel, so nothing noticed.

This is the same class as cycle 24 (a test whose fixture a tool deletes) and
cycle 11 (a documented command that does not exist): the artifact promised
something its contents did not include. Structural and offline -- it reads the
built sdist, so run after `python -m build`.
"""
import pathlib
import sys
import tarfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"

checks = 0
fails = []


def check(name, cond, detail=""):
    global checks
    checks += 1
    if cond:
        print(f"  OK   {name}")
    else:
        print(f"  FAIL {name}  {detail}")
        fails.append(name)


sdists = sorted(DIST.glob("specpack_mcp-*.tar.gz"))
if not sdists:
    # Not a skip: without an sdist this check protects nothing, and a silent
    # skip in a gate is the defect cycle 24 recorded. The gate builds first.
    print("FATAL: no sdist in dist/ -- run ./release.sh (it builds before testing)")
    sys.exit(1)

with tarfile.open(sdists[-1]) as tf:
    members = tf.getnames()

# Every fixture a test opens by path must be present in the sdist.
required = [
    ("tests/corpus/corpus.json.gz", "corpus recall fixture"),
    ("tests/tiny_spec.json", "small spec the client/paging tests compile"),
    ("tests/fixtures.py", "index fixture builder"),
    ("tests/test_corpus_recall.py", "the recall test itself"),
    # Cycle 30: test_launch_visible.py imports tools/check_launch_status.py.
    # Shipping the test without the tool makes it die on an ImportError, which
    # says nothing about whether a launch was visible.
    ("tests/test_launch_visible.py", "launch visibility test"),
    ("tools/check_launch_status.py", "the detector that test imports"),
    ("LICENSE", "license file"),
]
for rel, why in required:
    hit = any(m.endswith("/" + rel) or m == rel for m in members)
    check(f"sdist contains {rel} ({why})", hit, "missing from " + sdists[-1].name)

# The recall test must not be able to find its fixture nowhere: prove the path
# it hardcodes is the one that ships.
recall = (ROOT / "tests" / "test_corpus_recall.py").read_text(encoding="utf-8")
check("recall test points at the shipped fixture path",
      'os.path.join(HERE, "corpus", "corpus.json.gz")' in recall,
      "path in the test differs from the fixture shipped")

# And the fixture in the sdist must be the one on disk (same bytes), so a stale
# copy cannot ship.
import hashlib
local = ROOT / "tests" / "corpus" / "corpus.json.gz"
local_hash = hashlib.sha256(local.read_bytes()).hexdigest()
shipped_hash = None
with tarfile.open(sdists[-1]) as tf:
    for m in tf.getmembers():
        if m.name.endswith("tests/corpus/corpus.json.gz"):
            shipped_hash = hashlib.sha256(tf.extractfile(m).read()).hexdigest()
            break
check("sdist ships the current corpus fixture (same sha256)",
      shipped_hash == local_hash, f"local={local_hash[:16]} shipped={str(shipped_hash)[:16]}")

# Cycle 68: the sdist must not ship the scratch probes.
# MANIFEST.in says `recursive-include tools *.py`, so every probe*.py lying in
# tools/ at build time sails into the sdist. Measured on 0.1.23: 25 probe files
# shipped (187 members vs 182 published, and a rebuild could never match the
# published bytes because probes kept appearing after the gate ran). A reader
# installing from source received this project's scratch work, and the sdist
# hash silently depended on which probes happened to exist.
probes = []
with tarfile.open(sdists[-1]) as tf:
    for m in tf.getmembers():
        base = m.name.rsplit("/", 1)[-1]
        if "/tools/" in m.name and base.startswith("probe"):
            probes.append(m.name)
check("sdist ships no scratch probe scripts from tools/",
      not probes, f"{len(probes)} shipped, e.g. {probes[:3]}")

with open(ROOT / "MANIFEST.in", encoding="utf-8") as f:
    manifest = f.read()
check("MANIFEST.in excludes probe scripts explicitly",
      "exclude tools/probe" in manifest,
      "no `exclude tools/probe*` line: the next probe added to tools/ ships silently")

# Cycle 73: `exclude tools/probe*` was not enough — it only stopped the probes.
# Every other maintainer script in tools/ still shipped: 0.1.24 carried 46 of
# them, 7 embedding the build machine's home path, and the sdist hash changed whenever one
# was added. That is exactly why rebuilding the published 0.1.24 could not
# reproduce its bytes: the three members that differed were content, not tar
# metadata (mode/mtime/uid were identical and the normaliser was idempotent).
#
# The allowlist below is the measured dependency set: running the shipped tests
# that reference tools/ against all 81 tools and against these 4 gives 9/9 both
# ways with zero regressions. So this ships no more than the tests execute, and
# no less.
ALLOWED_TOOLS = {
    "check_launch_status.py",   # imported by test_launch_visible.py
    "normalize_wheel.py",       # executed by test_wheel_umask.py
    "normalize_sdist.py",       # executed by test_reproducible_build.py
    "site_guard.py",            # executed by test_gate_restore.py
}
shipped_tools = set()
with tarfile.open(sdists[-1]) as tf:
    for m in tf.getmembers():
        if m.isfile() and "/tools/" in m.name and m.name.endswith(".py"):
            shipped_tools.add(m.name.rsplit("/", 1)[-1])

check("sdist ships ONLY the allowlisted tools", shipped_tools <= ALLOWED_TOOLS,
      f"extra: {sorted(shipped_tools - ALLOWED_TOOLS)[:6]}")
check("sdist ships EVERY tool its own tests execute", ALLOWED_TOOLS <= shipped_tools,
      f"missing: {sorted(ALLOWED_TOOLS - shipped_tools)}")

# The manifest must name them one by one, not wildcard the directory: a wildcard
# is precisely what made the hash depend on what happened to be in tools/.
# Cycle 73: scan DIRECTIVES only — the first version of this check matched the
# string inside the explanatory comment above and failed on a correct manifest.
manifest_directives = [ln.strip() for ln in manifest.splitlines()
                       if ln.strip() and not ln.strip().startswith("#")]
check("MANIFEST.in names each shipped tool explicitly",
      all(f"include tools/{t}" in manifest_directives for t in ALLOWED_TOOLS)
      and not any(d.startswith("recursive-include tools")
                  for d in manifest_directives),
      "a `recursive-include tools` directive lets new maintainer scripts ship silently")

# Cycle 73: the build-path leak is measured on the artefact a reader gets, not on
# the tree. Those files are pre-existing and out of scope here, so this check pins
# the measured count and fails if it GROWS.
#
# Cycle 90: the pin used to be the literal 14, and it silently stopped pinning.
# Two files (negative_control_sdist_tools73.py, this one) now assemble the path at
# run time -- on purpose, so the control does not ship its own leak -- which took
# the real baseline to 13. A constant of 14 then absorbed exactly ONE new leak, and
# that is the M3 mutation of the cycle-73 control: the net was green while the
# defect it exists to catch walked through. Measured, not guessed: with the pin at
# 14 the mutation produced 14 files and 9/10 checks passed; the tree has 15 files
# containing '/home/' of which 13 carry the mark into the sdist.
#
# So the budget is DERIVED from the tree, not hardcoded. A file in tests/ that
# mentions a build path today is allowed to mention it tomorrow; any file that
# carries one into the artefact without being in that set is NEW and fails.
LEAK_MARK = b"/home/" + b"hermes"
TREE_MENTIONS = set()
for _p in (ROOT / "tests").glob("*.py"):
    _t = _p.read_text(encoding="utf-8", errors="replace")
    if "/home/" in _t:
        TREE_MENTIONS.add(_p.name)
# a shipped test may only carry the mark if the tree file it comes from carries one
LEAK_BUDGET = len(TREE_MENTIONS)
leaks = []
with tarfile.open(sdists[-1]) as tf:
    for m in tf.getmembers():
        if m.isfile() and LEAK_MARK in tf.extractfile(m).read():
            leaks.append(m.name)
check("the sdist carries no NEW build-machine paths", len(leaks) <= LEAK_BUDGET,
      f"{len(leaks)} files, budget {LEAK_BUDGET} "
      f"(baseline = tree files under tests/ that mention a build path)")
check("every leaking file is one the tree already had",
      {n.rsplit('/', 1)[-1] for n in leaks} <= TREE_MENTIONS,
      f"new: {sorted({n.rsplit('/', 1)[-1] for n in leaks} - TREE_MENTIONS)[:6]}")

# Cycle 84: the package SOURCE inside the published artefact must be the source on
# disk, not a test's mutation of it. Measured cause: tests/test_reproducible_build.py
# proved content sensitivity by appending "# test_reproducible_build content marker"
# to the real specpack/__init__.py; the runner's 180 s timeout killed it mid-mutation,
# the marker stayed, and 0.1.29 shipped a wheel AND sdist whose __init__.py carried
# it (142 B instead of 100 B). No check compared the shipped module source with the
# tree, so nothing noticed. Comparing bytes is what makes that impossible: the
# mutation-based test now works in a shadow copy, and this is the net under it.
SRC_MARK = b"content marker"
src_disk = (ROOT / "specpack" / "__init__.py").read_bytes()
check("the tree's specpack/__init__.py carries no test leftover",
      SRC_MARK not in src_disk, f"{len(src_disk)} B")
with tarfile.open(sdists[-1]) as tf:
    member = [m for m in tf.getmembers()
              if m.name.endswith("specpack/__init__.py")]
    shipped_src = tf.extractfile(member[0]).read() if member else b""
check("the sdist's specpack/__init__.py is byte-identical to the tree's",
      shipped_src == src_disk,
      f"shipped={len(shipped_src)} B tree={len(src_disk)} B")


print(f"\n{checks - len(fails)}/{checks} checks passed")
if fails:
    print("FAILURES:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("SDIST SHIPS ITS OWN TEST FIXTURES")

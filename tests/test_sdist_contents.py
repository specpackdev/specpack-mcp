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

print(f"\n{checks - len(fails)}/{checks} checks passed")
if fails:
    print("FAILURES:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("SDIST SHIPS ITS OWN TEST FIXTURES")
